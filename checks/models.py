"""Which Mistral models can the key really call? python checks/models.py (cost: less than one cent)"""
import os

from dotenv import load_dotenv

try:
    from mistralai.client import Mistral  # SDK v3
except ImportError:
    from mistralai import Mistral  # SDK v1/v2

load_dotenv()
c = Mistral(api_key=os.environ["MISTRAL_API_KEY"])
ids = sorted({m.id for m in c.models.list().data if any(k in m.id for k in ("large", "medium", "small"))})
for i in ids:
    try:
        c.chat.complete(model=i, messages=[{"role": "user", "content": "OK"}], max_tokens=3)
        print("OK  ", i)
    except Exception as e:
        print("NO  ", i, str(e)[:90])
