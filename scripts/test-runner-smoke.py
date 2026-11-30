"""在临时小仓库中验收测试入口，不启动主服务或调用真设备。"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parent
POWERSHELL = shutil.which("powershell")


@unittest.skipUnless(POWERSHELL and shutil.which("node"), "需要 Windows PowerShell 和 Node")
class RunnerSmokeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="aionshome-runner-smoke-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scripts = self.root / "scripts"
        self.scripts.mkdir()
        for filename in ("run-tests.ps1", "test-runner-python.py", "test-runner-node.cjs"):
            shutil.copy2(SCRIPTS / filename, self.scripts / filename)
        self.server = self.root / "aion-chat"
        self.server.mkdir()

    def invoke(self, *args, env=None):
        return subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
             str(self.scripts / "run-tests.ps1"), *args],
            cwd=self.root,
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=45,
        )

    def test_required_module_and_fresh_junit_report(self):
        (self.server / "test_unit.js").write_text("require('node:test')('unit', () => {});\n")
        (self.server / "test_ui.js").write_text("// playwright\nthrow Error('wrong profile');\n")
        (self.scripts / "test-profiles.json").write_text(json.dumps({
            "mainUnittest": ["test_main.py"], "mainPytest": ["test_main.py"],
            "mainJs": ["test_unit.js"], "loungePytest": ["test_lounge.py"],
        }))
        android = self.root / "AionApp"
        wrapper = android / "gradle" / "wrapper"
        wrapper.mkdir(parents=True)
        (wrapper / "gradle-wrapper.jar").touch()
        (wrapper / "gradle-wrapper.properties").touch()
        (android / "local.properties").touch()
        (android / "gradlew.bat").write_text("@exit /b 0\n")
        old = android / "app" / "build" / "test-results" / "testDebugUnitTest"
        old.mkdir(parents=True)
        (old / "TEST-stale.xml").write_text('<testsuite><testcase name="stale"/></testsuite>')
        jdk = self.root / "fake-jdk"
        (jdk / "bin").mkdir(parents=True)
        for tool in ("java.exe", "javac.exe"):
            (jdk / "bin" / tool).touch()

        result = self.invoke("-Profile", "fast", env={**os.environ, "JAVA_HOME": str(jdk)})
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("找不到会客室 Python", result.stdout)
        self.assertIn("未生成本次测试报告（退出码 0）", result.stdout)
        self.assertRegex(result.stdout, r"node:test\s+1\s+0\s+0\s+")
        self.assertNotIn("wrong profile", result.stdout)

    def test_all_skipped_and_no_matching_files_are_not_passes(self):
        (self.server / "test_skipped.js").write_text("require('node:test').skip('skipped', () => {});\n")
        for pattern, expected in (
            ("test_skipped", "全部跳过"),
            ("test_not_here", "没有匹配的测试文件"),
        ):
            with self.subTest(pattern=pattern):
                result = self.invoke("-Suite", "js", "-Filter", pattern)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(expected, result.stdout)


if __name__ == "__main__":
    unittest.main()
