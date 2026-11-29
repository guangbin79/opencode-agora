"""main 入口旋钮消费面（设计 §3/§4.8/R20）：env 缺省/env 文件层/旋钮 fail-fast/实例身份/载荷漂移自检。

Req: F218——v2 装配族（assemble/issue_root/root_poison/health 线程/service.json
v2 落点）随 v2 栈删除；service.json 落点/env 缺省/root 牌 stdout 固定位的 v3
等价锚归 test_v3_deployed_entrypoint.py；此处保留纯函数行为锚。
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agorad.main import env_config, instance_identity, \
    load_env_file, main, payload_drift_note, \
    quick_limits_from_env, verify_ceiling_from_env, verify_timeout_from_env

ROOT = Path(__file__).resolve().parent.parent


class TestEnvConfig(unittest.TestCase):
    def test_home_defaults_to_plaza(self):  # Req: F6
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch("agorad.main.pointer_home", return_value=None), \
             mock.patch("agorad.main.discover", return_value=(None, None)):
            # pointer_home 隔离（F226 实证泄漏）：live ~/.agora-home 指旧径会压过
            # 缺省层——改名前缺省与指针值巧合相等掩盖了这层环境依赖
            home, url, _pw = env_config()
        self.assertEqual(home, str(Path.home() / ".agents-agora-plaza"))
        self.assertIsNone(url)  # 无 service.json、无 env 显式 → None（main 报错）

    def test_explicit_home_wins(self):  # Req: F6
        with mock.patch.dict(os.environ, {"AGORA_HOME": "/tmp/x"}), \
             mock.patch("agorad.main.discover", return_value=(None, None)):
            home, _, _pw = env_config()
        self.assertEqual(home, "/tmp/x")

    def test_oc_discovery_from_service_json(self):  # Req: F6（T5：AGORA_OC_URL 发现来源实证）
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch("agorad.main.discover",
                        return_value=("http://127.0.0.1:49374", "pw")):
            url, password = env_config()[1:]
        self.assertEqual(url, "http://127.0.0.1:49374")
        self.assertEqual(password, "pw")

    def test_oc_url_missing_exits_2_and_names_it(self):  # Req: F6
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch("agorad.main.discover", return_value=(None, None)):
            import io
            err = io.StringIO()
            with mock.patch("sys.stderr", err):
                rc = main()
        self.assertEqual(rc, 2)
        self.assertIn("AGORA_OC_URL", err.getvalue())


class TestVerifyTimeoutConfig(unittest.TestCase):
    def test_default_and_positive_fraction(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(verify_timeout_from_env(), 300)
        with mock.patch.dict(os.environ, {"AGORA_VERIFY_TIMEOUT": "0.25"}, clear=True):
            self.assertEqual(verify_timeout_from_env(), 0.25)

    def test_invalid_values_fail_fast(self):
        for raw in ("", "abc", "0", "-1", "nan", "inf", "-inf"):
            with self.subTest(raw=raw), \
                 mock.patch.dict(os.environ, {"AGORA_VERIFY_TIMEOUT": raw}, clear=True):
                with self.assertRaises(ValueError) as cm:
                    verify_timeout_from_env()
                self.assertIn("AGORA_VERIFY_TIMEOUT", str(cm.exception))


class TestVerifyCeilingConfig(unittest.TestCase):
    def test_unset_returns_none_and_value_parses(self):  # Req: F36
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(verify_ceiling_from_env())  # 未设＝None（缺省 4×软顶）
        with mock.patch.dict(os.environ, {"AGORA_VERIFY_CEILING": "9600"}, clear=True):
            self.assertEqual(verify_ceiling_from_env(), 9600.0)

    def test_invalid_values_fail_fast(self):  # Req: F36
        for raw in ("", "abc", "0", "-1", "nan", "inf"):
            with self.subTest(raw=raw), \
                 mock.patch.dict(os.environ, {"AGORA_VERIFY_CEILING": raw}, clear=True):
                with self.assertRaises(ValueError) as cm:
                    verify_ceiling_from_env()
                self.assertIn("AGORA_VERIFY_CEILING", str(cm.exception))


class TestEnvFileDefaults(unittest.TestCase):
    """agorad.env 旋钮缺省层（ag-fc67bc）：加载/优先级/缺文件/坏行容错。"""

    def test_load_priority_and_read_points(self):  # Req: ag-fc67bc
        tmp = tempfile.mkdtemp()
        try:
            d = Path(tmp) / ".agora"
            d.mkdir(parents=True)
            (d / "agorad.env").write_text(
                "# 注释\nAGORA_VERIFY_TIMEOUT=3600\n"
                "AGORA_VERIFY_CEILING=\"14400\"\n"
                "\n坏行无等号\n=空键\nexport AGORA_VERIFY_TIMEOUT=1\n"
                "AGORA_HOME=/elsewhere\nAGORA_HEALTH_INTERVAL=60\n"
                "AGORA_HEALTH_INTERVAL=99\n",
                encoding="utf-8")
            with mock.patch.dict(os.environ, {"AGORA_HOME": tmp}, clear=True):
                self.assertEqual(load_env_file(), {
                    "AGORA_VERIFY_TIMEOUT": "3600",
                    "AGORA_VERIFY_CEILING": "14400",
                    "AGORA_HEALTH_INTERVAL": "60"})
                self.assertNotIn("export AGORA_VERIFY_TIMEOUT", os.environ)
                self.assertEqual(os.environ["AGORA_HOME"], tmp)  # 保留键不被重定向
                # 读取点自动受益（原纯读 os.environ 的事故面）
                self.assertEqual(verify_timeout_from_env(), 3600.0)
                self.assertEqual(verify_ceiling_from_env(), 14400.0)
            with mock.patch.dict(os.environ,
                                 {"AGORA_HOME": tmp, "AGORA_VERIFY_TIMEOUT": "600"},
                                 clear=True):
                load_env_file()
                self.assertEqual(verify_timeout_from_env(), 600.0)  # 显式 env 优先
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_missing_file_silent(self):  # Req: ag-fc67bc
        with mock.patch.dict(os.environ, {"AGORA_HOME": "/nonexistent-agora-fx"},
                             clear=True):
            self.assertEqual(load_env_file(), {})
            self.assertNotIn("AGORA_VERIFY_TIMEOUT", os.environ)


class TestQuickLimitsConfig(unittest.TestCase):
    """F65 quick 包络旋钮：缺省/env 覆盖/坏值 fail-fast（VERIFY_TIMEOUT 同款）。"""

    def test_defaults_and_override(self):  # Req: F65
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(quick_limits_from_env(), (3, 30))
        with mock.patch.dict(os.environ, {"AGORA_QUICK_MAX_FILES": "5",
                                          "AGORA_QUICK_MAX_LINES": "40"},
                             clear=True):
            self.assertEqual(quick_limits_from_env(), (5, 40))

    def test_invalid_values_fail_fast(self):  # Req: F65
        for name, raw in (("AGORA_QUICK_MAX_FILES", "0"),
                          ("AGORA_QUICK_MAX_FILES", "-1"),
                          ("AGORA_QUICK_MAX_FILES", "abc"),
                          ("AGORA_QUICK_MAX_LINES", "0"),
                          ("AGORA_QUICK_MAX_LINES", "2.5")):
            with self.subTest(name=name, raw=raw), \
                 mock.patch.dict(os.environ, {name: raw}, clear=True):
                with self.assertRaises(ValueError) as cm:
                    quick_limits_from_env()
                self.assertIn(name, str(cm.exception))


class TestInstanceIdentityWiring(unittest.TestCase):
    """F96 实例身份：hostname＋AGORA_HOME realpath 指纹，装配注入 Gitx。"""

    def test_identity_shape_and_stability(self):  # Req: F96
        import socket
        tmp = tempfile.mkdtemp()
        try:
            iid = instance_identity(tmp)
            self.assertTrue(iid.startswith(socket.gethostname() + "-"))
            self.assertRegex(iid, r"[0-9a-f]{8}$")  # sha256(home realpath) 前 8 位
            self.assertEqual(iid, instance_identity(tmp))  # 同 home 跨调用稳定
            self.assertNotEqual(iid, instance_identity(tmp + "/x"))  # 异 home 互异
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestPayloadDriftNote(unittest.TestCase):
    """Req: P2-13 版本指纹自检：载荷 PAYLOAD_VERSION 对源仓 HEAD。"""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self._git("init", "-q", "-b", "main")
        self._git("-c", "user.email=t@t", "-c", "user.name=t",
                  "commit", "-q", "--allow-empty", "-m", "init")
        self.payload = self.tmp / "payload"
        self.payload.mkdir()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True,
                              capture_output=True, text=True)

    def _write_version(self, sha):
        (self.payload / "PAYLOAD_VERSION").write_text(
            f"{self.repo}\n{sha}\n", encoding="utf-8")

    def test_missing_fingerprint_silent(self):  # 源码树直跑/pkg 模式
        self.assertIsNone(payload_drift_note(self.payload))

    def test_match_silent(self):
        self._write_version(self._git("rev-parse", "HEAD").stdout.strip())
        self.assertIsNone(payload_drift_note(self.payload))

    def test_drift_warns(self):
        pinned = self._git("rev-parse", "HEAD").stdout.strip()
        self._write_version(pinned)
        self._git("-c", "user.email=t@t", "-c", "user.name=t",
                  "commit", "-q", "--allow-empty", "-m", "advance")
        note = payload_drift_note(self.payload)
        self.assertIn("版本漂移", note)
        self.assertIn(pinned[:8], note)
        self.assertIn("install.sh", note)

    def test_git_failure_silent(self):  # 源仓消失/网络病不拦启动
        self._write_version("0" * 40)
        shutil.rmtree(self.repo)
        self.assertIsNone(payload_drift_note(self.payload))


if __name__ == "__main__":
    unittest.main()
