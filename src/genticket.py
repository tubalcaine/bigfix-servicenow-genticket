"""
genticket.py - Generate ServiceNow tickets when BigFix actions fail
"""
import argparse
import json
import logging
import sys
import time

import besapi
import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

parser = argparse.ArgumentParser(
    description="Generate ServiceNow incidents for BigFix action failures."
)
parser.add_argument("-s", "--bfserver", help="address:port of BigFix server", nargs="?")
parser.add_argument("-u", "--bfuser", help="BigFix REST API Username", nargs="?")
parser.add_argument("-p", "--bfpass", help="BigFix REST API Password", nargs="?")
parser.add_argument("-S", "--snurl", help="ServiceNow API Base URL", nargs="?")
parser.add_argument("-U", "--snuser", help="ServiceNow API Username", nargs="?")
parser.add_argument("-P", "--snpass", help="ServiceNow API Password", nargs="?")
parser.add_argument(
    "-l", "--log-level",
    choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
    default="INFO",
    help="Logging verbosity level (default: INFO). DEBUG emits full API payloads.",
)
parser.add_argument("days", type=int, help="Number of days to look back for failures")
args = parser.parse_args()

missing = [
    name
    for name, val in [
        ("--bfserver", args.bfserver),
        ("--bfuser", args.bfuser),
        ("--bfpass", args.bfpass),
        ("--snurl", args.snurl),
        ("--snuser", args.snuser),
        ("--snpass", args.snpass),
    ]
    if val is None
]
if missing:
    parser.error(f"Missing required arguments: {', '.join(missing)}")

logging.basicConfig(
    level=getattr(logging, args.log_level),
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("genticket.log"),
    ],
)
logger = logging.getLogger(__name__)

bf_server = args.bfserver
bf_username = args.bfuser
bf_password = args.bfpass

sn_url = args.snurl
sn_username = args.snuser
sn_password = args.snpass

BIGFIX_SESSION_RELEVANCE_QUERY = f"""\
(id of it, name of it, multiple flag of it, \
((id of it, name of it) of action of it, status of it, start time of it, \
end time of it, (id of it, name of it) of computer of it) \
of results whose ((status of it as string as lowercase) \
is contained by set of ("failed"; "locked"; "user cancelled"; \
"download failed"; "expired before execution"; "error"; "transcoding error"; \
"hash mismatch"; "disk free limited"; "disk limited"; "invalid signature") \
and (end time of it > (now - {args.days}*day))) of \
(it; member actions of it)) of bes actions whose (name of it as lowercase \
does not contain "(test)" and not exists parent group of it and \
time issued of it > now - {args.days}*day)""".strip()

ticketHash = {}
try:
    with open("genticketData.json", "r", encoding="utf-8") as ticketFile:
        ticketHash = json.load(ticketFile)
    logger.info("Loaded %d existing ticket records from genticketData.json", len(ticketHash))
except FileNotFoundError:
    logger.info("No existing genticketData.json found; starting fresh")
except json.JSONDecodeError as err:
    logger.error("genticketData.json is malformed and will be ignored: %s", err)

logger.debug("BigFix Session Relevance query:\n%s", BIGFIX_SESSION_RELEVANCE_QUERY)

try:
    bfsession = besapi.besapi.BESConnection(bf_username, bf_password, f"https://{bf_server}")
except Exception:
    logger.critical("Failed to connect to BigFix server %s", bf_server, exc_info=True)
    sys.exit(1)

try:
    bf_result = bfsession.post(
        "query",
        data={"relevance": BIGFIX_SESSION_RELEVANCE_QUERY, "output": "json"},
    )
except Exception:
    logger.critical("BigFix relevance query failed", exc_info=True)
    sys.exit(1)

if bf_result.request.status_code not in range(200, 300):
    logger.critical("BigFix query returned HTTP %s", bf_result.request.status_code)
    sys.exit(1)

try:
    actions = json.loads(bf_result.text)
except json.JSONDecodeError:
    logger.critical("BigFix response was not valid JSON: %s", bf_result.text)
    sys.exit(1)

logger.debug("BigFix query result:\n%s", json.dumps(actions, indent=2))
logger.info("BigFix returned %d action failure row(s)", len(actions.get("result", [])))

sn_session = requests.Session()
sn_session.auth = (sn_username, sn_password)

for row in actions.get("result", []):
    action_top = row[0]
    action_name = row[1]

    sub_id = row[3][0][0]
    sub_name = row[3][0][1]
    sub_failure = row[3][1]
    sub_fail_start = row[3][2]
    sub_fail_end = row[3][3]
    sub_comp_id = row[3][4][0]
    sub_comp_name = row[3][4][1]

    TICKET_KEY = f"{action_top}-{sub_comp_id}"

    if TICKET_KEY in ticketHash:
        logger.info(
            "Skipping %s on %s — ticket already created at %s",
            action_name, sub_comp_name, time.ctime(ticketHash[TICKET_KEY]),
        )
        continue

    logger.info(
        "Processing failure: action %s (%s) on %s (%s), status: %s",
        action_name, action_top, sub_comp_name, sub_comp_id, sub_failure,
    )

    post = {
        "description": (
            f"BigFix action failed for endpoint {sub_comp_name}. "
            f"The BigFix action {action_name} id {action_top} failed for computer "
            f"{sub_comp_name} id {sub_comp_id} with status {sub_failure}. "
            f"Sub action {sub_name} id {sub_id} was the first failed item."
        ),
        "short_description": f"Action ({action_top}){action_name} failed for {sub_comp_name}",
        "urgency": "2",
        "cmdb_ci": sub_comp_name,
    }

    logger.debug("ServiceNow POST payload:\n%s", json.dumps(post, indent=2))

    try:
        snresult = sn_session.post(
            f"{sn_url}/api/now/table/incident",
            json=post,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            verify=False,
        )
        logger.debug(
            "ServiceNow response: HTTP %s\n%s", snresult.status_code, snresult.text
        )

        if snresult.status_code in range(200, 300):
            logger.info(
                "Ticket created for action %s on %s", action_name, sub_comp_name
            )
            ticketHash[TICKET_KEY] = time.time()

            try:
                with open("genticketData.json", "w", encoding="utf-8") as ticketFile:
                    json.dump(ticketHash, ticketFile, indent=2)
            except OSError:
                logger.error("Failed to write genticketData.json", exc_info=True)

            try:
                with open(
                    f"SNAPI-{action_top}-{sub_comp_id}.json", "a", encoding="utf-8"
                ) as restFile:
                    json.dump(post, restFile, indent=4)
            except OSError:
                logger.error(
                    "Failed to write SNAPI-%s-%s.json", action_top, sub_comp_id, exc_info=True
                )
        else:
            logger.error(
                "ServiceNow returned HTTP %s for action %s / computer %s: %s",
                snresult.status_code, action_top, sub_comp_id, snresult.text,
            )

    except requests.RequestException:
        logger.error(
            "ServiceNow POST failed for action %s / computer %s",
            action_top, sub_comp_id, exc_info=True,
        )

logger.info("Run complete")
