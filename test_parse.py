import app.coros_mcp
from app.coros_mcp import parse_sport_records

print("importing from:", app.coros_mcp.__file__)
text = "1. Outdoor Run - 2026-11-26\n   Duration: 51:37 | Distance: 7.07 km\n   LabelId: 482025253696995328 | SportType: 100\n"
r = parse_sport_records({"content": [{"type": "text", "text": text}]})
print("PARSED:", len(r))
print(r)