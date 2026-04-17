# bigfix-servicenow-genticket
## A proof-of-concept integration between BigFix and ServiceNow

A proof-of-concept Python script that bridges BigFix (endpoint management) and ServiceNow (ITSM). On each run it looks back N days for BigFix action failures and opens a ServiceNow incident for every new failure it hasn't already ticketed.

---

## Overall Flow

```
1. Parse CLI args; validate all required flags are present
2. Configure logging (console + genticket.log)
3. Load genticketData.json into ticketHash dict (deduplication memory)
4. Build Session Relevance query string with the --days value interpolated
5. Connect to BigFix via besapi and POST the query
6. For each failure row returned:
      a. Derive composite key  →  "{action_id}-{computer_id}"
      b. Skip if key already in ticketHash
      c. Build ServiceNow POST payload
      d. POST payload to ServiceNow incident table
      e. On 2xx response: record key + timestamp in ticketHash
      f. Write ticketHash back to genticketData.json
      g. Write per-ticket JSON file  SNAPI-{action_id}-{computer_id}.json
7. Log "Run complete"
```

---

## BigFix REST API Usage

### Authentication
Uses the [`besapi`](https://github.com/jgstew/besapi) library:

```python
bfsession = besapi.besapi.BESConnection(username, password, "https://host:port")
```

`besapi` handles session authentication automatically.

### Query
- Endpoint: `POST https://{bf_server}/api/query`
- Body parameters:
  - `relevance` — the Session Relevance query (see below)
  - `output=json`

### Session Relevance Query (key logic)
The query is a single BigFix Session Relevance expression that returns a nested tuple for each failing action result. It does three things at once:

1. **Selects top-level BES Actions** — excludes actions whose name contains `"(test)"`, excludes member actions of groups (to avoid duplicates), and restricts to actions issued within the lookback window (`--days`).
2. **Drills into results** — for each action, pulls only results whose status is in the failure set: `failed | locked | user cancelled | download failed | expired before execution | error | transcoding error | hash mismatch | disk free limited | disk limited | invalid signature`, AND whose end time is within the lookback window.
3. **Returns fields**: for each failing result — action ID, action name, isMultipleActionGroup flag, then per-result: sub-action ID/name, failure status, start time, end time, computer ID/name.

### Response parsing
The JSON response has a `result` key containing an array of rows. Each row is a nested array:
```
row[0]       → top-level action ID
row[1]       → top-level action name
row[2]       → isMultipleActionGroup (bool)
row[3][0][0] → sub-action ID
row[3][0][1] → sub-action name
row[3][1]    → failure status string
row[3][2]    → failure start time
row[3][3]    → failure end time
row[3][4][0] → computer ID
row[3][4][1] → computer name
```

SSL verification is disabled (`verify=False`) to accommodate self-signed enterprise certs.

---

## ServiceNow REST API Usage

### Endpoint
`POST {sn_url}/api/now/table/incident`

This is the low-level ServiceNow Table API — it writes directly to the incident table, bypassing any configured business rules, field validations, or workflow triggers that a higher-level ServiceNow API would invoke.

### Authentication
HTTP Basic Auth via a `requests.Session` (`sn_username`, `sn_password`).

### Payload (JSON)
```json
{
  "description":       "BigFix action failed for endpoint <computer>. The BigFix action <name> id <id> failed for computer <name> id <id> with status <status>. Sub action <sub_name> id <sub_id> was the first failed item.",
  "short_description": "Action (<action_id>)<action_name> failed for <computer_name>",
  "urgency":           "2",
  "cmdb_ci":           "<computer_name>"
}
```

Headers: `Accept: application/json`, `Content-Type: application/json`.

### Error handling
The POST is wrapped in a try/except. A ticket key is recorded in `ticketHash` only on a 2xx response — non-2xx responses are logged as errors and the failure remains eligible for retry on the next run.

---

## Deduplication / State Persistence

- **File**: `genticketData.json` — a flat JSON dict: `{ "action_id-computer_id": unix_timestamp, ... }`
- Read at startup; written after every successfully created ticket.
- Composite key `"{action_top}-{sub_comp_id}"` uniquely identifies one action's failure on one computer.
- If the key already exists in the dict, the failure is skipped (no duplicate ticket).

---

## Output Files Generated Per Run

| File | Content |
|------|---------|
| `genticket.log` | Appended each run; log level controlled by `--log-level` |
| `genticketData.json` | Running deduplication store; updated after each successfully created ticket |
| `SNAPI-{action_id}-{comp_id}.json` | The exact JSON payload sent to ServiceNow for each new ticket (appended, not overwritten) |

---

## Usage

```bash
pipenv install

python src/genticket.py \
  -s <bfserver:port> \
  -u <bigfix_user> \
  -p <bigfix_pass> \
  -S <https://instance.service-now.com> \
  -U <sn_user> \
  -P <sn_pass> \
  [-l {DEBUG,INFO,WARNING,ERROR,CRITICAL}] \
  <days>
```

`--log-level` defaults to `INFO`. Use `DEBUG` to emit full API request and response payloads to the log.

---

## Known Limitations

- **Proof-of-concept only** — not production-ready.
- **Credentials passed as plain CLI arguments** — no secure storage. Local password policies make a single universal solution problematic.
- **Direct ServiceNow Table API** — bypasses edits, validations, and business rules. Your ServiceNow team will likely have a higher-level API for submitting incidents that you should use instead.
- **No unit tests.**
