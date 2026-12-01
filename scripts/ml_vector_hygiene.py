import os, json, urllib.request
from collections import Counter
TOKEN = os.environ["OWNER_TOKEN"]; BASE = "https://robot-api-1rgi.onrender.com"
def get(p):
    r = urllib.request.Request(BASE + p); r.add_header("X-Owner-Token", TOKEN)
    return json.loads(urllib.request.urlopen(r, timeout=60).read())
items = []
for off in (0, 200, 400, 600):
    items += get("/signals?limit=200&offset=%d" % off).get("items", [])
cnt = Counter(); dirty = []
for s in items:
    if s.get("status") != "closed": continue
    p = s.get("plan") or {}; ml = p.get("ml") or {}
    if ml.get("feature_version") != 7: continue
    f = ml.get("features") or {}
    if not f:
        cnt["no_features"] += 1; continue
    sd = float(f.get("stop_distance_pct") or 0)
    adx = float(f.get("adx14") or 0)
    reg = str(p.get("regime") or "")
    if sd <= 0:
        cnt["zero_stop_dist"] += 1; dirty.append(s["id"])
    elif reg.startswith("trend") and adx <= 0:
        cnt["zero_adx_trend"] += 1; dirty.append(s["id"])
    else:
        cnt["clean"] += 1
print(dict(cnt))
print("грязные id:", dirty[:40])
