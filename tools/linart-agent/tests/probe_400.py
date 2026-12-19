import json, sys, requests
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from linart_cad import openai_tools, SYSTEM_PROMPT
model = sys.argv[1] if len(sys.argv) > 1 else "qwen3-coder-next"
r = requests.post("http://127.0.0.1:1234/v1/chat/completions", json={
    "model": model, "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": "make a 10 mm cube"}],
    "tools": openai_tools(), "max_tokens": 300}, timeout=600)
print(r.status_code, r.text[:1500])
