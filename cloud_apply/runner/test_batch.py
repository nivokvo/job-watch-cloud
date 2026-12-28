"""Regression for the Linux argument-size limit, using synthetic data only."""
import importlib
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
from types import SimpleNamespace


def check(command, **kw):
    assert max(map(len,command)) < 1024
    assert command[-2:] == ["--data-binary","@-"]
    assert len(kw["input"].encode()) > 131072
    assert len(json.loads(kw["input"])["questions"]) == 24
    return SimpleNamespace(stdout='{"answers":{"v1":{"noul":0.5},"b1":{"noul":0.1},"o1":{"noul":0}}}')


with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    Path("private.json").write_text(json.dumps({k:"x" for k in ("GATE_PROFILE","GATE_Q1","GATE_Q2","GATE_QO")}))
    Path("gemini.env").write_text("GEMINI_API_KEY=sample")
    core=importlib.import_module("core")
    with patch.object(core.subprocess,"run",side_effect=check):
        result=core.dec_gate([dict(id=i,name="role",desc="я"*3600) for i in range(8)],full=True)
        assert result[1]==dict(fit=0.5,office=0.0)
