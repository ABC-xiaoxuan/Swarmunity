"""Unit tests for HTTP Byte-Range (206 Partial Content) media streaming in media_viewer."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from zhongling.media_viewer import RangeNotSatisfiableError, read_raw_media_range


class MediaRangeStreamingTests(unittest.TestCase):
    def test_range_206_bounded_chunk_and_headers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "clip.mp4"
            payload = bytes([i % 251 for i in range(1000)])
            p.write_bytes(payload)

            # Open-ended Range: bytes=0- is capped to max_chunk_bytes
            status, chunk, mime, headers = read_raw_media_range(str(p), "bytes=0-", max_chunk_bytes=256)
            self.assertEqual(status, 206)
            self.assertEqual(len(chunk), 256)
            self.assertEqual(chunk, payload[:256])
            self.assertEqual(mime, "video/mp4")
            self.assertEqual(headers["Accept-Ranges"], "bytes")
            self.assertEqual(headers["Content-Range"], "bytes 0-255/1000")
            self.assertEqual(headers["Content-Length"], "256")

            # Safari 2-byte probe: bytes=0-1
            status, chunk, _, headers = read_raw_media_range(str(p), "bytes=0-1", max_chunk_bytes=256)
            self.assertEqual(status, 206)
            self.assertEqual(chunk, payload[:2])
            self.assertEqual(headers["Content-Range"], "bytes 0-1/1000")

            # Suffix range (MP4 moov atom at EOF): bytes=-100
            status, chunk, _, headers = read_raw_media_range(str(p), "bytes=-100", max_chunk_bytes=256)
            self.assertEqual(status, 206)
            self.assertEqual(chunk, payload[-100:])
            self.assertEqual(headers["Content-Range"], "bytes 900-999/1000")

            # HEAD request returns total Content-Length with empty body
            status, chunk, _, headers = read_raw_media_range(str(p), None, head_only=True)
            self.assertEqual(status, 200)
            self.assertEqual(chunk, b"")
            self.assertEqual(headers["Content-Length"], "1000")
            self.assertEqual(headers["Accept-Ranges"], "bytes")

            # Out-of-bounds range raises RangeNotSatisfiableError
            with self.assertRaises(RangeNotSatisfiableError) as ctx:
                read_raw_media_range(str(p), "bytes=2000-3000")
            self.assertEqual(ctx.exception.total_size, 1000)


if __name__ == "__main__":
    unittest.main()
