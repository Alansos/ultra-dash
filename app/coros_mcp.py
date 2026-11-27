"""Minimal client for COROS's MCP server (Streamable HTTP, JSON-RPC 2.0).

Documented surface (COROS's own docs, verified 2026-11-25):
- MCP endpoint: https://mcp.coros.com/mcp (regional: mcpus / mcpeu / mcpcn)
- Tool Guide (github.com/coroslab/COROS-MCP, docs/en/tools.md):
  - querySportRecords: startDate/endDate (yyyyMMdd), limit (default 20)
  - downloadActivityFitFiles: by labelId+sportType, or by startDate/endDate;
    limit default 5, max 10 per call; FIT downloads share a 50-file /
    24-hour quota per platform user.
  - queryActivityFitFileDownloadUrls: same params, returns download links
    for clients that cannot receive FIT files directly.

What COROS does NOT publish: the exact shape of a tool result. The Tool
Guide shows querySportRecords rendering as human-readable text, and lap
data as JSON. So every parser here is defensive: it accepts structured
content when present, JSON text when the text parses, and falls back to
regex-parsing the text summary. The sync path only depends on
downloadActivityFitFiles by date range (no labelId parsing needed), so a
change in the list format cannot break imports — only the summary.

No new dependency: plain httpx (already in the freeze) + stdlib json.
"""

import base64
import json
import re

import httpx

from app.coros_oauth import MCP_URL

PROTOCOL_VERSION = "2025-03-26"

# How many FIT files one sync may pull (COROS caps at 50/day/user).
MAX_FILES_PER_SYNC = 40


class CorosMcpError(Exception):
    """Anything that goes wrong talking to the COROS MCP server."""


def _text_blocks(result):
    """All text content of a tools/call result, concatenated.

    The live server sometimes double-encodes the summary as a JSON string
    (surrounding quotes, literal \\n escapes, zero real newlines). To the
    line-based parsers below that looks like one giant line, so no header
    ever matches and the parse returns []. Unwrap it here so every
    consumer sees real text.
    """
    parts = []
    for block in result.get("content", []) or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    text = "\n".join(parts)
    stripped = text.strip()
    if stripped.startswith('"'):
        try:
            decoded = json.loads(stripped)
        except (ValueError, TypeError):
            decoded = None
        if isinstance(decoded, str):
            return decoded
    return text


def _structured(result):
    """The structuredContent of a tools/call result, if any."""
    data = result.get("structuredContent")
    return data if isinstance(data, dict) else None


def _find_records(data):
    """Pull a list of activity dicts out of structured data, whatever key
    COROS happens to use. Returns [] when nothing list-like is found."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("records", "activities", "sportRecords", "data", "items"):
            value = data.get(key)
            if isinstance(value, list):
                return value
    return []


def _record_from_dict(d):
    """Normalize one activity record dict to our shape. Missing fields
    stay None — the sync never requires more than an identifier."""
    if not isinstance(d, dict):
        return None
    label = d.get("labelId") or d.get("label_id") or d.get("id")
    sport = d.get("sportType") or d.get("sport_type") or d.get("sportTypeCode")
    try:
        sport = int(sport) if sport is not None else None
    except (TypeError, ValueError):
        sport = None
    return {
        "label_id": str(label) if label is not None else None,
        "sport_type": sport,
        "date": d.get("date") or d.get("startDate") or d.get("startTime"),
        "distance_km": d.get("distanceKm") or d.get("distance_km") or d.get("distance"),
        "duration_s": d.get("durationSeconds") or d.get("duration_s") or d.get("duration"),
    }


_DURATION_RE = re.compile(r"(\d+):(\d{2}):(\d{2})")
_DURATION_FLEX_RE = re.compile(r"(\d+):(\d{2})(?::(\d{2}))?")
_HEADER_RE = re.compile(r"^\d+\.\s+.+?\s+(\d{4}-\d{2}-\d{2})")
_LABEL_RE = re.compile(r"LabelId:\s*(\d+)\s*\|\s*SportType:\s*(\d+)")
_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_KM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*km")


def parse_sport_records(result):
    """Parse a querySportRecords tools/call result into activity dicts.

    Tries, in order: structuredContent, JSON text, the text summary the
    Tool Guide shows (e.g. 'Sport(9807) — 2026-10-03' + 'Duration: 2:12:38
    | Distance: 12.03 km'). A record without an identifier is still
    returned — the sync only uses this list for reporting.
    """
    records = [_record_from_dict(d) for d in _find_records(_structured(result))]
    records = [r for r in records if r]
    if records:
        return records

    text = _text_blocks(result)
    if text.strip():
        try:
            parsed = json.loads(text)
            records = [_record_from_dict(d) for d in _find_records(parsed)]
            records = [r for r in records if r]
            if records:
                return records
        except (ValueError, TypeError):
            pass

    # Text-summary fallback. Two shapes exist in the wild:
    #  - the Tool Guide example: "Sport(9807) — 2026-10-03" + H:MM:SS durations
    #  - the real server format (seen live 2026-11-26): "1. Outdoor Run —
    #    2026-11-26" + M:SS or H:MM:SS durations + "LabelId: ... | SportType: ..."
    #    lines. The old parser only knew the first shape and returned [] on
    #    the real one — the sync then reported "nothing new" while 20 runs
    #    sat in the cloud.
    out = []
    current = None
    for line in text.splitlines():
        header_m = _HEADER_RE.match(line)
        date_m = _DATE_RE.search(line)
        if header_m:
            if current:
                out.append(current)
            current = {"label_id": None, "sport_type": None,
                       "date": header_m.group(1), "distance_km": None,
                       "duration_s": None}
            continue
        if date_m and "Sport(" in line:
            if current:
                out.append(current)
            current = {"label_id": None, "sport_type": None,
                       "date": date_m.group(1), "distance_km": None,
                       "duration_s": None}
            continue
        if current is None:
            continue
        label_m = _LABEL_RE.search(line)
        if label_m:
            current["label_id"] = label_m.group(1)
            current["sport_type"] = int(label_m.group(2))
        dur_m = _DURATION_FLEX_RE.search(line)
        if dur_m and "uration" in line:
            h_m_s = dur_m.groups()
            if h_m_s[2] is not None:
                current["duration_s"] = (int(h_m_s[0]) * 3600
                                         + int(h_m_s[1]) * 60 + int(h_m_s[2]))
            else:
                current["duration_s"] = int(h_m_s[0]) * 60 + int(h_m_s[1])
        km_m = _KM_RE.search(line)
        if km_m and "istance" in line:
            current["distance_km"] = float(km_m.group(1))
    if current:
        out.append(current)
    return out


def _file_from_dict(d):
    """Normalize one FIT file entry to {label_id, filename, data, url}."""
    if not isinstance(d, dict):
        return None
    url = d.get("fileUrl") or d.get("downloadUrl") or d.get("url")
    label = d.get("labelId") or d.get("label_id") or d.get("id")
    data = d.get("data") or d.get("file") or d.get("content")
    if isinstance(data, str):
        try:
            data = base64.b64decode(data)
        except Exception:
            data = None
    return {
        "label_id": str(label) if label is not None else None,
        "filename": d.get("fileName") or d.get("filename"),
        "data": data if isinstance(data, bytes) else None,
        "url": url,
    }


_URL_RE = re.compile(r"https?://\S+")


def extract_fit_files(result):
    """Parse a downloadActivityFitFiles tools/call result into file dicts.

    Handles, in order: embedded resource blobs (base64), structured/JSON
    entries with download URLs, and plain-text containing URLs. A file
    entry with neither bytes nor a URL is dropped.
    """
    files = []
    for block in result.get("content", []) or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "resource":
            resource = block.get("resource", {}) or {}
            blob = resource.get("blob")
            text = resource.get("text")
            data = None
            if isinstance(blob, str):
                try:
                    data = base64.b64decode(blob)
                except Exception:
                    data = None
            url = resource.get("uri") if isinstance(resource.get("uri"), str) and resource["uri"].startswith("http") else None
            if data is not None or url:
                files.append({
                    "label_id": None,
                    "filename": resource.get("name"),
                    "data": data,
                    "url": url,
                })
            elif isinstance(text, str):
                for found in _URL_RE.findall(text):
                    files.append({"label_id": None, "filename": None,
                                  "data": None, "url": found})
        elif block.get("type") == "text":
            text = block.get("text", "")
            if not text.strip():
                continue
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                parsed = None
            if parsed is not None:
                for entry in _find_records(parsed):
                    f = _file_from_dict(entry)
                    if f and (f["data"] is not None or f["url"]):
                        files.append(f)
                continue
            for found in _URL_RE.findall(text):
                files.append({"label_id": None, "filename": None,
                              "data": None, "url": found})

    for entry in _find_records(_structured(result)):
        f = _file_from_dict(entry)
        if f and (f["data"] is not None or f["url"]):
            files.append(f)
    return files


class CorosMcpClient:
    """A small MCP client for one COROS user, over Streamable HTTP.

    Usage: client = CorosMcpClient(access_token); client.initialize();
    client.list_activities(...); client.download_fit_files(...).
    Pass http_client (an httpx.Client, e.g. with a MockTransport) in tests.
    """

    def __init__(self, access_token, base_url=MCP_URL, http_client=None):
        # base_url is the FULL MCP endpoint URL — MCP_URL already ends in
        # "/mcp", so nothing is appended here. (An earlier version added
        # "/mcp" again and posted to /mcp/mcp, which COROS 404s with
        # "Static resource not found" — invisible in tests because the
        # mock transport never checked the request path.)
        self.mcp_url = base_url.rstrip("/")
        self.access_token = access_token
        self._http = http_client or httpx.Client(timeout=60)
        self._owns_http = http_client is None
        self._request_id = 0
        self._session_id = None
        self._initialized = False

    def close(self):
        if self._owns_http:
            self._http.close()

    def _headers(self):
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    def _parse_response(self, resp):
        """A Streamable HTTP response is either one JSON object, or an
        SSE stream of `data:` lines. Returns the last JSON-RPC message
        with a result/error, or None for an empty (202 notification) reply."""
        if resp.status_code in (202, 204) or not resp.content:
            return None
        if "mcp-session-id" in resp.headers:
            self._session_id = resp.headers["mcp-session-id"]
        content_type = resp.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            message = None
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    try:
                        parsed = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if isinstance(parsed, dict) and ("result" in parsed or "error" in parsed):
                        message = parsed
            return message
        try:
            return resp.json()
        except ValueError:
            raise CorosMcpError(f"Unparseable MCP response ({resp.status_code}): {resp.text[:200]}")

    def _post(self, payload):
        try:
            resp = self._http.post(self.mcp_url, json=payload, headers=self._headers())
        except httpx.HTTPError as exc:
            raise CorosMcpError(f"Could not reach the COROS MCP server: {exc}") from exc
        if resp.status_code == 401:
            raise CorosMcpError("COROS rejected the access token (401) — reconnect your account.")
        if resp.status_code >= 400:
            raise CorosMcpError(f"COROS MCP server error ({resp.status_code}): {resp.text[:200]}")
        return self._parse_response(resp)

    def _rpc(self, method, params=None):
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "id": self._request_id, "method": method}
        if params is not None:
            payload["params"] = params
        message = self._post(payload)
        if message is None:
            raise CorosMcpError(f"No reply from COROS for {method}")
        if "error" in message:
            err = message["error"]
            detail = err.get("message") if isinstance(err, dict) else str(err)
            raise CorosMcpError(f"COROS MCP error on {method}: {detail}")
        return message.get("result", {})

    def initialize(self):
        """MCP handshake. Safe to call twice (second call is a no-op)."""
        if self._initialized:
            return
        self._rpc("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "ultra-dash", "version": "0.1.0"},
        })
        # Notification: no id, no reply expected.
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True

    def call_tool(self, name, arguments):
        """Call one MCP tool; returns the raw result dict. Raises on
        isError results."""
        self.initialize()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise CorosMcpError(f"COROS tool {name} failed: {_text_blocks(result)[:200]}")
        return result

    def list_activities(self, start_date=None, end_date=None, limit=20):
        """Activities in a date window (dates as 'yyyyMMdd')."""
        args = {"limit": limit}
        if start_date:
            args["startDate"] = start_date
        if end_date:
            args["endDate"] = end_date
        return parse_sport_records(self.call_tool("querySportRecords", args))

    def download_fit_files(self, start_date=None, end_date=None,
                           label_id=None, sport_type=None, limit=5):
        """FIT files for one activity (labelId+sportType) or a date range.
        Returns [{label_id, filename, data, url}] — data is bytes when the
        server embedded the file, url when it only gave a download link."""
        args = {"limit": limit}
        if label_id:
            args["labelId"] = label_id
            if sport_type is not None:
                args["sportType"] = sport_type
        else:
            if start_date:
                args["startDate"] = start_date
            if end_date:
                args["endDate"] = end_date
        return extract_fit_files(self.call_tool("downloadActivityFitFiles", args))

    def download_file_bytes(self, url):
        """Fetch a FIT file from a download URL the MCP server returned.
        Tries with the bearer token first, then without (some links are
        pre-signed and reject extra auth)."""
        for headers in ({"Authorization": f"Bearer {self.access_token}"}, {}):
            try:
                resp = self._http.get(url, headers=headers, follow_redirects=True)
            except httpx.HTTPError as exc:
                raise CorosMcpError(f"Could not download {url}: {exc}") from exc
            if resp.status_code == 200:
                return resp.content
            if resp.status_code in (401, 403) and headers:
                continue
            raise CorosMcpError(f"Download failed ({resp.status_code}): {url}")
        raise CorosMcpError(f"Download failed: {url}")