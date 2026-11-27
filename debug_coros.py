"""One-off COROS diagnostic: print what the MCP server actually returns.

Run from the repo root:  venv\Scripts\python.exe debug_coros.py
Paste the output back. Nothing is imported and nothing is changed, except
that an expired access token is refreshed (same as a normal sync).
"""

from datetime import date, timedelta

from app import db
from app.coros_mcp import CorosMcpClient, extract_fit_files, parse_sport_records
from app.coros_oauth import refresh_tokens, token_expired


def _dump_tool_result(title, result):
    """Print a tools/call result in full: raw shape + what the parsers
    make of it. Uses _rpc so isError results are shown, not raised."""
    print(f"--- {title} ---")
    print("RAW RESULT KEYS:", list(result.keys()),
          "isError:", result.get("isError"))
    for block in result.get("content", []) or []:
        if block.get("type") == "text":
            print("TEXT BLOCK:")
            print(block.get("text", ""))
        elif block.get("type") == "resource":
            res = block.get("resource", {}) or {}
            print("RESOURCE keys:", list(res.keys()),
                  "uri:", res.get("uri"),
                  "name:", res.get("name"),
                  "blob len:", len(res.get("blob", "") or ""),
                  "text:", (res.get("text") or "")[:500])
        else:
            print("BLOCK type:", block.get("type"), str(block)[:500])
    if result.get("structuredContent") is not None:
        print("STRUCTURED:", str(result["structuredContent"])[:2000])
    files = extract_fit_files(result)
    print(f"PARSED FILES: {len(files)}")
    for f in files:
        print("  ", {k: (len(v) if k == "data" and v else v)
                     for k, v in f.items()})


def main():
    conn = db.get_connection()
    row = conn.execute("SELECT * FROM coros_connections LIMIT 1").fetchone()
    conn.close()
    if row is None:
        print("No COROS connection stored.")
        return
    c = dict(row)
    print("connection found, client_id:", c.get("client_id"))
    print("token expires_at:", c.get("expires_at"),
          "last_synced_at:", c.get("last_synced_at"))
    token = c["access_token"]
    if token_expired({"expires_at": c.get("expires_at")}):
        print("token expired, refreshing...")
        fresh = refresh_tokens(c["client_id"], c["refresh_token"])
        db.save_coros_connection(c["user_id"], fresh, c["client_id"],
                                 c.get("redirect_uri"))
        token = fresh["access_token"]
        print("refreshed ok")
    client = CorosMcpClient(token)
    today = date.today()
    start = (today - timedelta(days=30)).strftime("%Y%m%d")
    end = today.strftime("%Y%m%d")
    records = []
    try:
        print(f"--- querySportRecords {start} to {end} ---")
        try:
            result = client.call_tool(
                "querySportRecords",
                {"startDate": start, "endDate": end, "limit": 20})
            print("RAW RESULT KEYS:", list(result.keys()))
            for block in result.get("content", []) or []:
                if block.get("type") == "text":
                    print("TEXT BLOCK (first 1500 chars):")
                    print(block.get("text", "")[:1500])
                else:
                    print("BLOCK type:", block.get("type"),
                          str(block)[:500])
            if result.get("structuredContent") is not None:
                print("STRUCTURED:", str(result["structuredContent"])[:2000])
            records = parse_sport_records(result)
            print(f"PARSED: {len(records)} activities")
            for r in records:
                print("  ", r)
        except Exception as exc:  # noqa: BLE001 - diagnostic, show everything
            print("querySportRecords FAILED:", exc)

        # Date-range download over 7 days (the same shape the sync uses).
        week_start = (today - timedelta(days=7)).strftime("%Y%m%d")
        try:
            result = client._rpc("tools/call", {
                "name": "downloadActivityFitFiles",
                "arguments": {"startDate": week_start, "endDate": end,
                              "limit": 10}})
            _dump_tool_result(
                f"downloadActivityFitFiles, 7-day range "
                f"{week_start} to {end}", result)
        except Exception as exc:  # noqa: BLE001 - diagnostic
            print("7-day download FAILED:", exc)

        # Single-activity download by labelId — the path the sync will use.
        if records:
            first = records[0]
            try:
                result = client._rpc("tools/call", {
                    "name": "downloadActivityFitFiles",
                    "arguments": {"labelId": first["label_id"],
                                  "sportType": first["sport_type"],
                                  "limit": 5}})
                _dump_tool_result(
                    f"downloadActivityFitFiles by labelId "
                    f"{first['label_id']} (sport {first['sport_type']})",
                    result)
            except Exception as exc:  # noqa: BLE001 - diagnostic
                print("labelId download FAILED:", exc)
    finally:
        client.close()


if __name__ == "__main__":
    main()