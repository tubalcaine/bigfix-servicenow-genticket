# bigfix-servicenow-genticket
## A proof-of-concept integration between BigFix and ServiceNow

A proof-of-concept Python script that bridges BigFix (endpoint management) and ServiceNow (ITSM). On each run it looks back N days for BigFix action failures and opens a ServiceNow incident for every new failure it hasn't already ticketed.

---

## Overall Flow

```
1. Parse CLI args
2. Open/truncate servicenow-results.log
3. Load genticketData.json into ticketHash dict (deduplication memory)
4. Build Session Relevance query string with the --days value interpolated
5. Authenticate to BigFix and POST the query
6. For each failure row returned:
      a. Derive composite key  →  "{action_id}-{computer_id}"
      b. Skip if key already in ticketHash
      c. Build ServiceNow POST payload
      d. POST payload to ServiceNow incident table
      e. Record key + timestamp in ticketHash
      f. Write ticketHash back to genticketData.json
      g. Write per-ticket JSON file  SNAPI-{action_id}-{computer_id}.json
7. Log "Normal termination" to servicenow-results.log
```

---

## BigFix REST API Usage

### Authentication
- Uses `requests.Session` with HTTP Basic Auth (`bf_username`, `bf_password`)
- First call: `GET https://{bf_server}/api/login`  
  This establishes a session cookie that carries auth for subsequent calls.

### Query
- Endpoint: `POST https://{bf_server}/api/query`
- Content-Type: `application/x-www-form-urlencoded`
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

SSL verification is disabled (`verify=False`) for both BigFix calls to accommodate self-signed enterprise certs.

---

## ServiceNow REST API Usage

### Endpoint
`POST {sn_url}/api/now/table/incident`

This is the low-level ServiceNow Table API — it writes directly to the incident table, bypassing any configured business rules, field validations, or workflow triggers that a higher-level ServiceNow API would invoke.

### Authentication
Switches the `requests.Session` auth to ServiceNow credentials (`sn_username`, `sn_password`) — same session object reused from BigFix calls.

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

SSL verification is also disabled for ServiceNow.

### Error handling
The POST is wrapped in a try/except. On success or failure the result is logged to `servicenow-results.log`. Notably, the ticket key is recorded in `ticketHash` regardless of the HTTP status code — a commented-out block in the code shows the original intent was to gate on status 200, but currently a ServiceNow API error will silently suppress future retry attempts for that failure.

---

## Deduplication / State Persistence

- **File**: `genticketData.json` — a flat JSON dict: `{ "action_id-computer_id": unix_timestamp, ... }`
- Read at startup; written after every new ticket.
- Composite key `"{action_top}-{sub_comp_id}"` uniquely identifies one action's failure on one computer.
- If the key already exists in the dict, the failure is skipped (no duplicate ticket).

---

## Output Files Generated Per Run

| File | Content |
|------|---------|
| `servicenow-results.log` | Truncated and rewritten each run; contains run timestamp, full BigFix query + raw response, ServiceNow POST results |
| `genticketData.json` | Running deduplication store; updated after each new ticket |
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
  <days>
```

---

## Known Limitations

- **Proof-of-concept only** — not production-ready.
- **Credentials passed as plain CLI arguments** — no secure storage. Local password policies make a single universal solution problematic.
- **Direct ServiceNow Table API** — bypasses edits, validations, and business rules. Your ServiceNow team will likely have a higher-level API for submitting incidents that you should use instead.
- **No unit tests.**
- For production use, replace the `requests`-based BigFix integration with the [`besapi`](https://github.com/jgstew/besapi) module, which is actively maintained and pip-installable.
