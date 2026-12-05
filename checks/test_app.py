"""Headless UI test: python checks/test_app.py"""
import os

os.environ.setdefault("MISTRAL_MOCK", "1")
from streamlit.testing.v1 import AppTest  # noqa: E402

at = AppTest.from_file("../app.py", default_timeout=300).run()
assert not at.exception, at.exception
print("sections:", [h.value for h in at.header])
print("metrics:", [(m.label, m.value) for m in at.metric])
at.button[0].click().run()
assert not at.exception, at.exception
print("proposal:", at.subheader[0].value)
approve = [b for b in at.button if "Approve" in b.label][0]
approve.click().run()
assert not at.exception, at.exception
print("decision:", [s.value for s in at.success] or [i.value for i in at.info])
print("OK")
