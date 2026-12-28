"""Simulate quota exhaustion and recovery without subscription access."""
import os
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

with tempfile.TemporaryDirectory() as tmp:
    os.chdir(tmp)
    Path("private.json").write_text(json.dumps(dict(FACTS={},RESUMES=[],SCHEDULE="",TOPICS={},
                                                 QUESTIONS={},TEST_SENTENCE="",PROMPT="")))
    import candidate as c
    with patch.object(c,"pi_chatgpt",side_effect=[c.SubscriptionUnavailable("limit"),["ready"]]) as first, \
         patch.object(c,"sol",return_value=["reserve"]) as backup:
        assert c.ask([], "test", {})==(["reserve"],c.BACKUP)
        assert c.ask([], "test", {})==(["reserve"],c.BACKUP)
        assert first.call_count==1 and backup.call_count==2
        with patch("time.time",return_value=c.RETRY_AT+1):
            assert c.ask([], "test", {})==(["ready"],c.MODEL)
        assert c.RETRY_AT==0 and backup.call_count==2
    import quota
    for used,protected in ((6,False),(79,False),(80,True),(96,True),(None,True)):
        with patch.object(quota,"read_quota",return_value=[(10080,used,None)]):
            try:
                c.check_backup_quota({},tmp)
            except c.SubscriptionUnavailable:
                assert protected
            else:
                assert not protected
    with patch.object(quota,"read_quota",return_value=[(300,85,None),(10080,6,None)]):
        assert quota.remaining({},None,tmp)==15
