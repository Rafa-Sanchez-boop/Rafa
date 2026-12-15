import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import rafa_trader_ingest as m

class IngestTests(unittest.TestCase):
    def test_requires_reply_to_supported_file(self):
        self.assertIsNone(m.media_info({"text":"/estudiar"}))
        self.assertIsNone(m.media_info({"reply_to_message":{"document":{
            "file_id":"f","file_unique_id":"u","file_name":"bad.exe"}}}))
    def test_video_limit(self):
        msg={"reply_to_message":{"video":{"file_id":"f","file_unique_id":"u","file_size":m.MAX_BYTES+1}}}
        self.assertIsNone(m.media_info(msg))
        msg["reply_to_message"]["video"]["file_size"]=1000
        self.assertEqual(m.media_info(msg)[2],".mp4")
    def test_queue_deduplicated(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(m,"ROOT",Path(tmp)), \
             patch.object(m,"DB",Path(tmp)/"study.db"), patch.dict(os.environ,{"OPENAI_API_KEY":"test"}):
            msg={"reply_to_message":{"document":{"file_id":"f","file_unique_id":"u","file_name":"lesson.txt"}}}
            self.assertIn("cola",m.enqueue(msg))
            self.assertIn("registrado",m.enqueue(msg))
            self.assertIn("queued",m.status())
    def test_no_key_no_queue(self):
        with patch.dict(os.environ,{"OPENAI_API_KEY":""}):
            self.assertIn("Falta",m.enqueue({"reply_to_message":{"voice":{"file_id":"f","file_unique_id":"u"}}}))

if __name__=="__main__":
    unittest.main()
