"""Req: F123 verify/review 登记命令 shell 语法预检（/bin/sh -n 无执行）。

事实修正（任务页）：gate 生产 runner 是 subprocess.Popen(cmd, shell=True)，
true && true 等按 shell 语义执行——合法 &&/||/|/;/相对 cd/多行 shell 必须
放行；预检只拒真语法错误，方言与生产一致（/bin/sh -n -c）。预检器自身
不可用（/bin/sh 缺失/OSError/超时）＝fail-closed 拒登记，不静默放行。

Req: F218——v2 栈驱动段（SyntaxGateTest 经 v2 TaskService 三入口/审计行）
随 v2 删除：三入口接线锚归 test_v3_task_service（tasksvc verify_hygiene
注入）；_with_shell_exports 契约锚归 test_v3_gate_port（gateverify
with_shell_exports）；此处保留纯检查器契约（F212 已改址 v3 新家）。
"""
import shutil
import tempfile
import unittest

from agorad.verify_hygiene import find_verify_hygiene_issues  # Req: F212 搬家改址


class ShellSyntaxCheckerTest(unittest.TestCase):
    """纯检查器契约：SHELL_SYNTAX finding 形状＋静态检查语义与顺序保持。"""

    def setUp(self):
        self.project = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.project, ignore_errors=True)

    def test_blocks_unclosed_quote(self):  # Req: F123 A2
        out = find_verify_hygiene_issues('echo "open', self.project)
        self.assertEqual([f["code"] for f in out], ["SHELL_SYNTAX"])
        self.assertTrue(out[0]["blocking"])

    def test_finding_shape_and_fragment_truncated(self):  # Req: F123 A2
        cmd = "echo 'open\n" + "x" * 200  # 多行长命令：fragment 安全截断
        out = find_verify_hygiene_issues(cmd, self.project)
        self.assertEqual(len(out), 1)
        f = out[0]
        self.assertEqual(set(f), {"code", "fragment", "hint", "blocking"})
        self.assertEqual(f["code"], "SHELL_SYNTAX")
        self.assertNotIn("\n", f["fragment"])  # 审计行单行安全
        self.assertLessEqual(len(f["fragment"]), 100)
        self.assertTrue(f["fragment"].startswith("echo"))

    def test_allows_multiline_heredoc(self):  # Req: F123 A1
        out = find_verify_hygiene_issues(
            "cat <<'EOF'\nbody line\nEOF\necho done", self.project)
        self.assertEqual(out, [])

    def test_static_checks_semantics_and_order_preserved(self):  # Req: F123
        """语法过关后既有 ABSOLUTE_CD/PROJECT_PATH 判定与顺序零变化。"""
        cmd = f"cd /tmp && cat {self.project}/f.txt"
        out = find_verify_hygiene_issues(cmd, self.project)
        self.assertEqual([f["code"] for f in out],
                         ["ABSOLUTE_CD", "PROJECT_PATH"])


if __name__ == "__main__":
    unittest.main()
