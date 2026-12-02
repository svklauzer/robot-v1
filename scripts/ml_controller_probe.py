# scripts/ml_controller_probe.py
import sys
sys.path.insert(0, "apps/api")
from services.ml_controller import MLController

class Stub:
    def status(self):
        return {"label_kind": "net_r", "label_min_r": 0.5,
                "feature_version": 7, "trained_at": "probe", "metrics": {}}
    def predict(self, cand):
        return 0.42

c = MLController()
c._get_labeler = lambda: Stub()
for mode in ("off", "shadow", "advisory", "full_auto"):
    c._mode = lambda m=mode: m
    r = c.evaluate_candidate({"side": "long", "regime": "trend_up_candidate",
                              "net_rr_tp1": 0.5, "net_rr_tp2": 2.0})
    print(f"{mode:10} action={r.get('action'):12} score={r.get('ml_score')} reason={r.get('reason')}")
    assert r.get("action") != "passthrough" or mode == "off", f"{mode}: упал в fail-open"
print("OK: все четыре ветки возвращают решение")