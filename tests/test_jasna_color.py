"""用合成色块验证修复前后的色彩留档。"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from server import jasna_color


class JasnaColorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def video(self, name, v=150, matrix="bt709"):
        path = self.root / name
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=1280x720:d=2:r=10", "-vf",
                        f"format=yuv420p,geq=lum=120:cb=110:cr={v}", "-c:v", "libx264", "-preset", "ultrafast",
                        "-qp", "1", "-colorspace", matrix, "-color_range", "tv", str(path)], check=True)
        return path

    def test_tag_change_and_pixel_shift(self):
        source = self.video("原片.mp4")
        same = jasna_color.compare(source, source)
        self.assertEqual((same["changed_tags"], same["shift"]["yuv"]), ({}, [0, 0, 0]))
        self.assertEqual(len(same["samples"]), jasna_color.SAMPLES)
        # 像素不变、只有标签变化时，显示颜色仍会偏移。
        tagged = jasna_color.compare(source, self.video("标签.mp4", matrix="smpte170m"))
        self.assertEqual(tagged["changed_tags"], {"color_space": ["bt709", "smpte170m"]})
        self.assertEqual(tagged["output"]["bitstream"]["color_space"], "smpte170m")
        self.assertTrue(all(abs(x) < 0.5 for x in tagged["shift"]["yuv"]))
        self.assertGreater(max(map(abs, tagged["shift"]["rgb"])), 2)
        # 像素本身偏红时，V 与 R 同时升高。
        log = self.root / "logs" / "abc.log"
        text = jasna_color.archive(log, source, self.video("偏红.mp4", v=160), task_id="abc")
        record = json.loads(jasna_color.archive_path(log).read_text())
        self.assertAlmostEqual(record["shift"]["yuv"][2], 10, delta=0.5)
        self.assertGreater(record["shift"]["rgb"][0], 15)
        self.assertEqual(record["task_id"], "abc")
        self.assertIn("显示偏移 RGB +", text)


if __name__ == "__main__":
    unittest.main()
