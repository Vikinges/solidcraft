import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from linart_cad import Cad
cad = Cad()
cad.run_tool("enclosure", {"name": "T", "inner_width": 50, "inner_depth": 40, "inner_height": 20, "lid": False})
th = cad.d.call("inspect.thickness", min="1.2 mm")
print(json.dumps({k: th[k] for k in th if k in ("thinnest", "overall_thinnest", "bodies")}, default=str)[:1500])
cad2 = cad.run_tool("enclosure", {"name": "U", "inner_width": 50, "inner_depth": 40, "inner_height": 20, "lid": False, "screws": False, "x": 100})
th = cad.d.call("inspect.thickness", min="1.2 mm")
print(json.dumps(th.get("bodies"), default=str)[:1500])
cad.close()
