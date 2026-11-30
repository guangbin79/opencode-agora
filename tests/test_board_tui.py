"""T8 board_tui 模型层契约：build_rows 渲染模型＋handle_key 键位（纯函数，F10/F5）。

curses 壳薄不可测，smoke 走 `--selftest` 一帧渲染（stub agorad 真进程）。
"""
import fcntl
import http.server
import json
import os
import pty
import select
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import types
import unittest
import unittest.mock
from pathlib import Path

import board_tui
from board_tui import (Action, Row, _flat, _row_text, build_rows, clamp_view,
                       detail_page, doctor_page, draw_board, draw_page,
                       handle_key, load_board, rel_time, run, session_titles,
                       try_alarm, try_cancel, try_nudge)

ROOT = Path(__file__).resolve().parent.parent
NOW = 1000.0


def trow(state="running", disp="main", worker="w1", title="目标", last_seen=940.0):
    return {"title": title, "state": state, "dispatcher_sid": disp,
            "worker_sid": worker, "created": 0.0, "last_seen": last_seen,
            "chain_depth": 1, "fail_streak": 0}


def snap(**tasks):
    return {"tasks": tasks, "chain": list(tasks)}


def model(rows=(), sel=0, **kw):
    m = {"rows": list(rows), "sel": sel, "view": "board", "confirm": None,
         "input": None, "buf": "", "filter": "", "bucket": None,
         "proj": False, "gexpanded": set(), "prompt": False,
         "prompt_task": None}
    m.update(kw)
    return m


def task_rows(rows):
    return [r for r in rows if r.kind == "task"]


class TestBuildRows(unittest.TestCase):
    def test_chain_tree_indent(self):  # Req: F10
        s = snap(t1=trow(disp="main", worker="w1"),
                 t2=trow(disp="w1", worker="w2"),
                 t3=trow(disp="w2", worker="w3"))
        rows = build_rows(s, [], now=NOW, expanded={"t1", "t2"})  # 全展开看缩进
        self.assertEqual([(r.tid, r.depth) for r in task_rows(rows)],
                         [("t1", 0), ("t2", 1), ("t3", 2)])

    def test_in_gate_done_shows_verifying(self):  # Req: F54
        s = snap(t1=trow("done"), t2=dict(trow("done"), in_gate=True))
        st = {r.tid: r.state for r in task_rows(build_rows(s, [], now=NOW))}
        self.assertEqual(st, {"t1": "done", "t2": "done·验证中"})

    def test_awaiting_external_shows_handoff_not_merged(self):  # Req: F101
        """external handoff 驻留态独立显示＋commit/base 可见——不误判 merged
        （着色域仍在飞）。"""
        d = {"mode": "external_branch", "status": "awaiting_external",
             "commit": "a1b2c3d4e5", "base": "9f8e7d6c5b", "attempt": 2}
        s = snap(t1=trow("done"), t2=dict(trow("done"), delivery=d))
        rows = {r.tid: r for r in task_rows(build_rows(s, [], now=NOW))}
        self.assertEqual(rows["t1"].state, "done")
        self.assertEqual(rows["t2"].state, "done·待外部")
        self.assertEqual(rows["t2"].note, "@a1b2c3d←9f8e7d6#2")  # handoff 事实列
        self.assertEqual(rows["t2"].domain, "fly")  # 不按 merged 着色
        text = _row_text(rows["t2"])
        self.assertIn("done·待外部", text)
        self.assertIn("@a1b2c3d←9f8e7d6#2", text)

    def test_five_bucket_rows(self):  # Req: F10
        s = snap(t1=trow("merged"), t2=trow("closed"), t3=trow("verify_failed"),
                 t4=trow("reopened"), t5=trow("dispatched"), t6=trow("done"),
                 t7=trow("blocked"), t8=trow("cancelled"), t9=trow("todo"))
        buckets = [r for r in build_rows(s, [], now=NOW) if r.kind == "bucket"]
        self.assertEqual([r.title for r in buckets],
                         ["1 Merged 2", "2 In-flight 5", "3 Failed 0",
                          "4 Blocked 1", "5 Cancelled 1"])

    def test_color_domain_verify_failed_reopened_in_flight(self):  # Req: F10
        s = snap(t1=trow("verify_failed"), t2=trow("reopened"), t3=trow("running"),
                 t4=trow("merged"), t5=trow("blocked"), t6=trow("cancelled"))
        dom = {r.tid: r.domain for r in task_rows(build_rows(s, [], now=NOW))}
        self.assertEqual(dom, {"t1": "fly", "t2": "fly", "t3": "fly",
                               "t4": "merged", "t5": "blocked", "t6": "gone"})

    def test_bucket_failed_delivery_matches_server(self):  # Req: ag-419ad3
        """客户端 _bucket 与 adapter.buckets 对齐：blocked＋
        delivery.status=failed→失败（不再错显 Blocked 桶）。"""
        b = board_tui._bucket
        self.assertEqual(b({"state": "blocked", "delivery": {
            "status": "failed"}}), "失败")
        self.assertEqual(b({"state": "blocked"}), "阻塞")  # 无 delivery 键
        self.assertEqual([b({"state": s, "delivery": None})
                          for s in ("blocked", "merged", "cancelled",
                                    "running")],
                         ["阻塞", "已合并", "已取消", "在飞"])
        self.assertEqual(board_tui._domain(
            {"state": "blocked", "delivery": {"status": "failed"}}),
            "blocked")  # 失败桶沿用 blocked 色
        # 本地计数兜底端到端：失败条目归失败桶
        s = snap(t1=dict(trow("blocked"), delivery={"status": "failed"}),
                 t2=trow("blocked"))
        buckets = [r.title for r in build_rows(s, [], now=NOW)
                   if r.kind == "bucket"]
        self.assertEqual(buckets, ["1 Merged 0", "2 In-flight 0",
                                   "3 Failed 1", "4 Blocked 1",
                                   "5 Cancelled 0"])

    def test_f125_note_priority_escalate_wait_artifact(self):  # Req: F125 A7/H
        """note 列最小产物观测：escalate > wait > art 优先；
        gate artifact 显示 art:<phase>:<rc>（rc 必须保留）。"""
        art = {"path": "state/gate-artifacts/t3/x", "phase": "verify", "rc": 1}
        ga = dict(trow("done"), in_gate=True, gate_artifact=art)
        s = snap(t1=dict(trow(), waiting_on="t9", gate_artifact=art),
                 t2=dict(trow(), waiting_on="t9"),
                 t3=ga)
        ev = [{"event": "escalate", "task": "t1", "kind": "quality"}]
        rows = {r.tid: r for r in task_rows(build_rows(s, ev, now=NOW))}
        self.assertEqual(rows["t1"].note, "quality")  # escalate 最高
        self.assertEqual(rows["t2"].note, "wait:t9")  # wait 压过 art
        self.assertEqual(rows["t3"].note, "art:verify:1")
        self.assertIn("art:verify:1", _row_text(rows["t3"]))  # rc 可见
        # runner_exception 产物 rc=None：显示 '-' 不泄漏 Python None 字面量
        none_rc = dict(trow("done"), in_gate=True,
                       gate_artifact={"path": "p/a", "phase": "verify",
                                      "rc": None})
        rows = {r.tid: r for r in task_rows(
            build_rows(snap(t4=none_rc), [], now=NOW))}
        self.assertEqual(rows["t4"].note, "art:verify:-")

    def test_escalate_events_four_kinds_highlight(self):  # Req: F5
        ev = [{"event": "escalate", "task": "t1", "kind": "quality"},
              {"event": "escalate", "task": "t1", "kind": "dispatcher-dead"},
              {"event": "escalate", "task": "t2", "kind": "stalled"},  # F5 僵态提醒
              {"event": "dispatched", "task": "t1"},          # 非升级不亮
              {"event": "escalate", "task": "t2", "kind": "no-such-kind"}]
        rows = build_rows(snap(t1=trow(), t2=trow()), ev, now=NOW)
        events = [r for r in rows if r.kind == "event"]
        self.assertEqual([r.note for r in events],
                         ["quality", "dispatcher-dead", "stalled"])
        self.assertTrue(all(r.domain == "warn" for r in events))
        self.assertEqual(events[0].tid, "t1")  # 紧随其任务行

    def test_last_seen_relative(self):  # Req: F5
        self.assertEqual(rel_time(None, NOW), "-")
        self.assertEqual(rel_time(NOW - 5, NOW), "5s")
        self.assertEqual(rel_time(NOW - 90, NOW), "1m")
        self.assertEqual(rel_time(NOW - 7200, NOW), "2h")
        self.assertEqual(rel_time(NOW - 172800, NOW), "2d")
        s = snap(t1=trow(last_seen=940.0))
        self.assertEqual(task_rows(build_rows(s, [], now=NOW))[0].last_seen, "1m")

    def test_task_line_fixed_columns(self):  # Req: F10
        s = snap(t1=trow(last_seen=NOW - 5), t2=trow(last_seen=None))
        s["tasks"]["t1"]["project_dir"] = "/home/u/r1"
        s["tasks"]["t2"]["project_dir"] = "/home/u/r2"
        lines = [_row_text(r) for r in task_rows(build_rows(s, [], now=NOW))]
        self.assertEqual(lines[0].index("r1"), lines[1].index("r2"))  # repo 列起点与 last_seen 宽度无关
        c1 = lines[1].index("r2")
        self.assertEqual(lines[1][c1 - 7:c1 - 2], "-    ")  # 缺失 last_seen 定宽 5

    def test_buckets_server_global_and_local_fallback(self):  # Req: gt-6def73
        s = {"tasks": {"t1": trow("merged")}, "chain": ["t1"],
             "buckets": {"已合并": ["t1", "t9"], "在飞": ["t2"], "失败": [],
                         "阻塞": [], "已取消": []}}
        buckets = [r for r in build_rows(s, [], now=NOW) if r.kind == "bucket"]
        self.assertEqual([r.title for r in buckets],
                         ["1 Merged 2", "2 In-flight 1", "3 Failed 0",
                          "4 Blocked 0", "5 Cancelled 0"])  # 服务端全局口径（含本地 tasks 外的 t9）

    def test_forest_multi_root_default_folded(self):  # Req: gt-6def73
        s = {"tasks": {"A": trow(disp="main", worker="wa"),
                       "B": trow(disp="other", worker="wb"),
                       "A1": trow(disp="wa", worker="wa1")},
             "chain": ["A", "B", "A1"]}  # forest 序：根层 A、B 两棵树
        rows = build_rows(s, [], now=NOW)  # 默认折叠只显所有根行
        self.assertEqual([r.tid for r in task_rows(rows)], ["A", "B"])
        rows = build_rows(s, [], now=NOW, expanded={"A"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["A", "A1", "B"])

    def test_repo_column_from_project_dir(self):  # Req: gt-6def73
        s = snap(t1=trow(), t2=trow())
        s["tasks"]["t1"]["project_dir"] = "/home/u/myrepo"
        s["tasks"]["t2"]["project_dir"] = "/x/agents-agora__wt-1"
        repo = {r.tid: r.repo for r in task_rows(build_rows(s, [], now=NOW))}
        self.assertEqual(repo, {"t1": "myrepo",
                                "t2": "agents-agora__wt-1"})  # Path 尾段
        s["tasks"]["t2"].pop("project_dir")
        repo = {r.tid: r.repo for r in task_rows(build_rows(s, [], now=NOW))}
        self.assertEqual(repo["t2"], "")  # 缺失空串

    def test_detail_page_shows_project_dir(self):  # Req: gt-6def73
        d = {"task": dict(trow(), project_dir="/home/u/myrepo"), "events": []}
        self.assertIn("project_dir: /home/u/myrepo", detail_page(d))

    def test_filter_substring(self):  # Req: F10
        s = snap(t1=trow(title="登录页"), t2=trow(title="支付网关", state="blocked"),
                 t3=trow(title="账务"))
        rows = build_rows(s, [], filt="支付", now=NOW)
        self.assertEqual([r.tid for r in task_rows(rows)], ["t2"])
        self.assertTrue(any(r.kind == "bucket" for r in rows))  # 桶行恒在
        rows = build_rows(s, [], filt="t3", now=NOW)
        self.assertEqual([r.tid for r in task_rows(rows)], ["t3"])

    def test_bucket_view_filters_by_shared_mapping(self):  # Req: gt-6a26e5
        s = snap(t1=trow("merged"), t2=trow("closed"), t3=trow("verify_failed"),
                 t4=trow("blocked"), t5=trow("cancelled"))
        rows = build_rows(s, [], now=NOW, bucket="已合并")
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["t1", "t2"])  # merged+closed 都归"已合并"视图
        self.assertEqual([r.tid for r in task_rows(
            build_rows(s, [], now=NOW, bucket="在飞"))], ["t3"])
        self.assertEqual([r.tid for r in task_rows(
            build_rows(s, [], now=NOW, bucket="阻塞"))], ["t4"])
        self.assertEqual([r.tid for r in task_rows(
            build_rows(s, [], now=NOW, bucket="已取消"))], ["t5"])

    def test_bucket_view_and_filter_overlap(self):  # Req: gt-6a26e5
        s = snap(t1=trow(title="登录页"), t2=trow(title="登录重试", state="blocked"),
                 t3=trow(title="账务", state="blocked"))
        rows = build_rows(s, [], filt="登录", now=NOW, bucket="阻塞")  # AND：桶∩文本
        self.assertEqual([r.tid for r in task_rows(rows)], ["t2"])

    def test_bucket_view_keeps_counts_and_marks_active(self):  # Req: gt-6a26e5
        s = snap(t1=trow("merged"), t2=trow("running"), t3=trow("blocked"))
        rows = build_rows(s, [], now=NOW, bucket="在飞")   # 计数行不受视图切换影响
        self.assertEqual([r.title for r in rows if r.kind == "bucket"],
                         ["1 Merged 1", "*2 In-flight 1", "3 Failed 0",
                          "4 Blocked 1", "5 Cancelled 0"])
        rows = build_rows(s, [], now=NOW)
        self.assertEqual([r.title for r in rows if r.kind == "bucket"],
                         ["1 Merged 1", "2 In-flight 1", "3 Failed 0",
                          "4 Blocked 1", "5 Cancelled 0"])

    def test_bucket_view_penetrates_fold(self):  # Req: gt-6a26e5
        s = snap(A=trow(disp="main", worker="wa"),
                 A1=trow(disp="wa", worker="wa1", state="merged"))
        rows = build_rows(s, [], now=NOW, bucket="已合并")  # 折叠下命中深层同行
        self.assertEqual([r.tid for r in task_rows(rows)], ["A1"])


class TestHandleKey(unittest.TestCase):
    ROWS = [Row("bucket", title="在飞 1", domain="bucket"),
            Row("task", "t1", 0, "running", "目标", "ses-9", "1m", "", "fly")]

    def test_motion_jk_gG_clamped(self):  # Req: F10
        m = model(self.ROWS, sel=0)
        self.assertEqual(handle_key(m, "j").op, "move")
        self.assertEqual(m["sel"], 1)
        handle_key(m, "j")
        self.assertEqual(m["sel"], 1)  # 底钳制
        handle_key(m, "g")
        self.assertEqual(m["sel"], 1)  # g 跳顶落首任务行，不停桶头
        self.assertEqual(handle_key(m, "G").op, "move")
        self.assertEqual(m["sel"], 1)
        handle_key(m, "k")
        handle_key(m, "k")
        self.assertEqual(m["sel"], 1)  # 首任务行上方全桶头：原地不动不停桶头

    def test_jk_skip_bucket_headers(self):  # Req: F10
        rows = self.ROWS + [Row("bucket", title="失败 0", domain="bucket"),
                            Row("task", "t2", 0, "failed", "二", "ses-8", "2m", "", "fail")]
        m = model(rows, sel=1)
        handle_key(m, "j")                 # 越过"失败"桶头直达 t2
        self.assertEqual(m["sel"], 3)
        self.assertEqual(rows[m["sel"]].kind, "task")
        handle_key(m, "k")                 # 回程同样越过桶头
        self.assertEqual(m["sel"], 1)
        m = model([self.ROWS[0]])          # 纯桶列表：无行动行，钳端点不越界
        handle_key(m, "j")
        self.assertEqual(m["sel"], 0)

    def test_k_at_first_task_stays_on_bucket_void(self):  # Req: F10
        rows = [Row("bucket", title=f"桶 {i} 0", domain="bucket")
                for i in range(5)] + [
                Row("task", "t1", 0, "running", "目标", "ses-9", "1m", "", "fly"),
                Row("task", "t2", 0, "done", "二", "ses-8", "2m", "", "done")]
        m = model(rows, sel=5)             # 首个任务行
        handle_key(m, "k")                 # 上方全为桶头：原地不动，不停桶头
        self.assertEqual(m["sel"], 5)
        handle_key(m, "k")
        handle_key(m, "k")
        self.assertEqual(m["sel"], 5)      # 连按多次仍不变（光标不隐身）
        handle_key(m, "j")
        self.assertEqual(m["sel"], 6)      # 常规移动不回归
        handle_key(m, "k")
        self.assertEqual(m["sel"], 5)

    def test_enter_detail_h_back(self):  # Req: F10
        m = model(self.ROWS, sel=1)
        a = handle_key(m, "\n")
        self.assertEqual((a.op, a.task), ("detail", "t1"))
        self.assertEqual(m["view"], "detail")
        a = handle_key(m, "h")
        self.assertEqual((a.op, m["view"]), ("back", "board"))
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "\n").op, "noop")

    def test_l_tail_lowercase(self):  # Req: F132
        m = model(self.ROWS, sel=1)
        a = handle_key(m, "l")
        self.assertEqual((a.op, a.arg), ("tail", "ses-9"))
        self.assertEqual(m["view"], "tail")
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "l").op, "noop")

    def test_L_retired_noop(self):  # Req: F133
        self.assertEqual(handle_key(model(self.ROWS, sel=1), "L").op, "noop")
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "L").op, "noop")

    def test_d_doctor_r_refresh_q_quit(self):  # Req: F10
        m = model(self.ROWS)
        self.assertEqual((handle_key(m, "d").op, m["view"]), ("doctor", "doctor"))
        self.assertEqual(handle_key(m, "r").op, "refresh")
        self.assertEqual(handle_key(m, "q").op, "quit")

    def test_p_and_P_prompt_selected_task(self):  # Req: F73
        """p 直发默认自检；P 进自定义输入，Enter 带 arg、Esc 清空取消。"""
        m = model(self.ROWS, sel=1)
        self.assertEqual(handle_key(m, "p"),
                         Action("nudge", "t1", None))
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "p").op, "noop")

        m = model(self.ROWS, sel=1)
        self.assertEqual(handle_key(m, "P").op, "noop")  # 先武装输入，不发送
        self.assertIs(m["prompt"], True)
        self.assertEqual((m["input"], m["buf"]), ("", ""))
        self.assertEqual(m["prompt_task"], "t1")
        handle_key(m, "先")
        handle_key(m, " ")
        for c in "check":
            handle_key(m, c)
        a = handle_key(m, "\r")
        self.assertEqual(a, Action("nudge", "t1", "先 check"))
        self.assertIs(m["prompt"], False)
        self.assertIsNone(m["input"])
        self.assertIsNone(m["prompt_task"])

        m = model(self.ROWS, sel=1)
        handle_key(m, "P")
        handle_key(m, "x")
        self.assertEqual(handle_key(m, "\x1b"), Action("noop", None, None))
        self.assertIs(m["prompt"], False)
        self.assertIsNone(m["input"])
        self.assertIsNone(m["prompt_task"])

    def test_prompt_input_locks_target_across_reflow(self):  # Req: F73
        """P 时锁定目标任务：行序重排/选中漂移不换目标；目标消失则取消。"""
        m = model(self.ROWS, sel=1)
        handle_key(m, "P")
        for c in "check":
            handle_key(m, c)
        m["rows"] = [Row("bucket", title="在飞 1", domain="bucket"),
                     Row("task", "t2", 0, "running", "二", "ses-8", "2m",
                         "", "fly"),
                     Row("task", "t1", 0, "blocked", "目标", "ses-9", "3m",
                         "", "blocked")]
        m["sel"] = 1
        a = handle_key(m, "\r")
        self.assertEqual(a, Action("nudge", "t1", "check"))

        m = model(self.ROWS, sel=1)
        handle_key(m, "P")
        for c in "check":
            handle_key(m, c)
        m["rows"] = [Row("bucket", title="在飞 0", domain="bucket")]
        m["sel"] = 0
        self.assertEqual(handle_key(m, "\r").op, "noop")
        self.assertIs(m["prompt"], False)
        self.assertIsNone(m["prompt_task"])

    def test_prompt_keys_ignored_off_task_or_fullscreen(self):  # Req: F73
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "P").op, "noop")
        m = model(self.ROWS, sel=1, view="detail")
        self.assertEqual(handle_key(m, "p").op, "noop")
        self.assertEqual(handle_key(m, "P").op, "noop")
        self.assertIs(m.get("prompt"), False)

    def test_bang_alarm_selected_task(self):  # Req: F77
        """! 手动拍僵选中任务；桶头/全屏页不武装（p/P 同款守卫）。"""
        m = model(self.ROWS, sel=1)
        self.assertEqual(handle_key(m, "!"), Action("alarm", "t1", None))
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "!").op, "noop")
        self.assertEqual(
            handle_key(model(self.ROWS, sel=1, view="detail"), "!").op,
            "noop")

    def test_x_needs_confirm_then_y_cancels(self):  # Req: F11/F10
        m = model(self.ROWS, sel=1)
        a = handle_key(m, "x")
        self.assertEqual(a.op, "confirm")          # 第一击不动手，只出确认行
        self.assertEqual(m["confirm"], "t1")
        a = handle_key(m, "y")
        self.assertEqual((a.op, a.task), ("cancel", "t1"))
        self.assertIsNone(m["confirm"])
        self.assertEqual(handle_key(model(self.ROWS, sel=0), "x").op, "noop")

    def test_confirm_n_aborts_and_stray_y_ignored(self):  # Req: F11/F10
        m = model(self.ROWS, sel=1)
        handle_key(m, "x")
        self.assertEqual(handle_key(m, "n").op, "noop")
        self.assertIsNone(m["confirm"])
        self.assertEqual(handle_key(model(self.ROWS), "y").op, "noop")  # 无确认不动作

    def test_slash_input_mode_enter_applies_esc_aborts(self):  # Req: F10
        m = model(self.ROWS)
        handle_key(m, "/")
        self.assertIsNotNone(m["input"])
        handle_key(m, "支")
        self.assertEqual(handle_key(m, "j").op, "noop")  # 输入态下 j 是字符不是移动
        self.assertEqual(m["buf"], "支j")
        a = handle_key(m, "\r")
        self.assertEqual(a.op, "apply")
        self.assertEqual((m["filter"], m["input"]), ("支j", None))
        m = model(self.ROWS)
        handle_key(m, "/")
        handle_key(m, "x")
        self.assertEqual(handle_key(m, "\x1b").op, "noop")
        self.assertEqual((m["filter"], m["input"]), ("", None))
        m = model(self.ROWS)
        handle_key(m, "/")
        handle_key(m, "a")
        handle_key(m, "b")
        handle_key(m, "KEY_BACKSPACE")
        self.assertEqual(m["buf"], "a")

    def test_pages_ignore_x_and_slash_guard(self):  # Req: F11/F10
        m = model(self.ROWS, sel=1, view="detail")
        self.assertEqual(handle_key(m, "x").op, "noop")  # 全屏页不武装确认
        self.assertIsNone(m["confirm"])
        self.assertEqual(handle_key(m, "y").op, "noop")  # y 盲发被拒
        self.assertEqual(handle_key(model(self.ROWS, sel=1, view="doctor"), "x").op, "noop")
        m = model(self.ROWS, sel=1, view="tail")
        handle_key(m, "/")
        self.assertIsNone(m["input"])

    def test_unknown_key_ignored(self):  # Req: F10
        m = model(self.ROWS, sel=1)
        self.assertEqual(handle_key(m, "v").op, "noop")  # z 已成折叠键，另取未知键
        self.assertEqual(m["sel"], 1)

    def test_digit_keys_toggle_bucket_view(self):  # Req: gt-6a26e5
        m = model(self.ROWS, sel=1)
        a = handle_key(m, "2")
        self.assertEqual((a.op, m["bucket"]), ("apply", "在飞"))
        handle_key(m, "2")                 # 同键再按恢复全量
        self.assertIsNone(m["bucket"])
        handle_key(m, "5")
        self.assertEqual(m["bucket"], "已取消")
        handle_key(m, "0")                 # 0＝项目分组模式开关（不清桶，可叠加）
        self.assertIs(m["proj"], True)
        self.assertEqual(m["bucket"], "已取消")
        handle_key(m, "0")
        self.assertIs(m["proj"], False)    # 再按 0 退出分组模式
        self.assertEqual(handle_key(model(self.ROWS, sel=1, view="detail"), "2").op,
                         "noop")           # 全屏页不切换
        m = model(self.ROWS, sel=1, input="")
        handle_key(m, "2")                 # 输入态下数字是过滤字符
        self.assertEqual(m["buf"], "2")
        self.assertIsNone(m["bucket"])
        self.assertIn("1-5 bucket | 0 proj",
                      (ROOT / "board_tui.py").read_text(encoding="utf-8"))  # hint 0 键

    def test_hint_fold_wording_is_zZ_fold(self):  # Req: gt-87f3c2
        self.assertIn("z/Z fold",
                      (ROOT / "board_tui.py").read_text(encoding="utf-8"))


class TestClampView(unittest.TestCase):
    """视口滚动：clamp_view 就地改 top，四情形（draw_board 画前调用）。"""

    ROWS = [Row("bucket", title="在飞 9", domain="bucket")] + [
        Row("task", f"t{i}", 0, "running", "目标", "ses-9", "1m", "", "fly")
        for i in range(9)]

    def test_sel_below_window_scrolls_down(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=7, top=0)
        clamp_view(m, 5)
        self.assertEqual(m["top"], 3)          # sel>=top+visible → top=sel-visible+1

    def test_sel_above_window_scrolls_up(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=2, top=4)
        clamp_view(m, 5)
        self.assertEqual(m["top"], 2)          # sel<top → top=sel
        m = model(self.ROWS, sel=0, top=0)
        clamp_view(m, 5)
        self.assertEqual(m["top"], 0)          # top 不小于 0

    def test_sel_inside_window_no_move(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=4, top=2)
        clamp_view(m, 5)
        self.assertEqual(m["top"], 2)          # 屏内不动（含底边界 sel=top+visible-1）

    def test_gG_extremes_land_window(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=0, top=3)
        handle_key(m, "G")                     # 极值跳底：sel=9 → 视口贴底
        clamp_view(m, 5)
        self.assertEqual((m["sel"], m["top"]), (9, 5))
        handle_key(m, "g")                     # 极值跳顶落首任务行：sel=1 → top=sel
        clamp_view(m, 5)
        self.assertEqual((m["sel"], m["top"]), (1, 1))

    def test_j_at_last_row_stays(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=9, top=5)
        self.assertEqual(handle_key(m, "j").op, "move")
        self.assertEqual(m["sel"], 9)          # 末行 j 不再下移
        clamp_view(m, 5)
        self.assertEqual((m["sel"], m["top"]), (9, 5))  # top 不越 len-visible 界

    def test_k_at_first_row_stays(self):  # Req: gt-4cb57c
        m = model(self.ROWS, sel=0, top=0)
        self.assertEqual(handle_key(m, "k").op, "move")
        self.assertEqual(m["sel"], 0)          # 首行 k 不再上移
        clamp_view(m, 5)
        self.assertEqual(m["top"], 0)          # top 不越 0 界

    def test_rows_shrink_reclaims_top(self):  # Req: gt-4cb57c
        m = model(self.ROWS[:6], sel=5, top=5)  # 滚底后过滤/轮询致行流收缩
        clamp_view(m, 5)
        self.assertEqual((m["sel"], m["top"]), (5, 1))  # top 回收至 len-visible

    def test_bucket_visible_after_g(self):  # Req: gt-cb1075
        """桶行固顶：G 跳底再 g 回顶，桶行恒在可见窗（top 不低于桶行数）。"""
        nb = 5
        rows = [Row("bucket", title=f"桶 {i} 0", domain="bucket")
                for i in range(nb)] + [
                Row("task", f"t{i}", 0, "running", "目标", "ses-9", "1m", "", "fly")
                for i in range(20)]
        m = model(rows, sel=nb, top=0)
        clamp_view(m, 8, nb)
        self.assertEqual(m["top"], nb)         # 启动即见桶行＋首个任务行
        handle_key(m, "G")                     # 跳底：sel=24
        clamp_view(m, 8, nb)
        self.assertEqual(m["top"], 17)         # 贴底但 >= 桶行数
        self.assertGreaterEqual(m["top"], nb)  # 桶行在滚动窗外＝固顶恒画恒可见
        handle_key(m, "g")                     # 回顶落首任务行：sel=5
        clamp_view(m, 8, nb)
        self.assertEqual((m["sel"], m["top"]), (nb, nb))  # 桶行仍在窗内


class TestFoldTree(unittest.TestCase):
    """链树折叠＋DFS 聚簇：链 [A,B,A1,B1,A2]（A1 子 A、A2 子 A1、B1 子 B）。"""

    def _chain(self):  # Req: F10
        return snap(A=trow(disp="main", worker="wa"),
                    B=trow(disp="main", worker="wb"),
                    A1=trow(disp="wa", worker="wa1"),
                    B1=trow(disp="wb", worker="wb1"),
                    A2=trow(disp="wa1", worker="wa2"))

    def test_dfs_cluster_order(self):  # Req: F10
        rows = build_rows(self._chain(), [], now=NOW, expanded={"A", "A1", "B"})
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["A", "A1", "A2", "B", "B1"])  # 子代紧随父代，同层保链序

    def test_default_folded_roots_only(self):  # Req: F10
        rows = build_rows(self._chain(), [], now=NOW)  # expanded 缺省＝空集
        self.assertEqual([r.tid for r in task_rows(rows)], ["A", "B"])

    def test_expand_stepwise(self):  # Req: F10
        s = self._chain()
        rows = build_rows(s, [], now=NOW, expanded={"A"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["A", "A1", "B"])
        rows = build_rows(s, [], now=NOW, expanded={"A", "A1"})
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["A", "A1", "A2", "B"])  # B 未展开，B1 仍隐

    def test_z_toggles_expanded_in_place(self):  # Req: F10
        rows = [Row("bucket", title="在飞 1", domain="bucket"),
                Row("task", "t1", 0, "running", "目标", "ses-9", "1m", "", "fly")]
        m = model(rows, sel=1, expanded=set())
        exp = m["expanded"]
        a = handle_key(m, "z")
        self.assertEqual((a.op, a.task), ("fold", "t1"))
        self.assertEqual(m["expanded"], {"t1"})
        self.assertIs(m["expanded"], exp)          # 就地 toggle，不换集
        a = handle_key(m, "z")
        self.assertEqual((a.op, a.task), ("fold", "t1"))
        self.assertEqual(m["expanded"], set())
        self.assertEqual(handle_key(model(rows, sel=0, expanded=set()), "z").op,
                         "noop")                   # 桶头行不折叠
        self.assertEqual(
            handle_key(model(rows, sel=1, view="detail", expanded=set()),
                       "z").op, "noop")            # 全屏页不折叠

    def test_filter_penetrates_fold(self):  # Req: F10
        rows = build_rows(self._chain(), [], filt="A2", now=NOW)  # 折叠＋命中深层
        self.assertEqual([r.tid for r in task_rows(rows)], ["A2"])

    def test_deep_chain_no_recursion_limit(self):  # Req: F10
        n = 1500
        s = {"tasks": {f"t{i}": trow(disp="main" if i == 0 else f"w{i - 1}",
                                     worker=f"w{i}") for i in range(n)},
             "chain": [f"t{i}" for i in range(n)]}
        rows = build_rows(s, [], now=NOW, expanded=set())
        self.assertEqual([r.tid for r in task_rows(rows)], ["t0"])  # 折叠只显根
        rows = build_rows(s, [], now=NOW, expanded=set(s["tasks"]))
        self.assertEqual(len(task_rows(rows)), n)   # 全展开走完 DFS 不触递归上限


class TestGroupMode(unittest.TestCase):
    """0 键项目分组视图＋z 组展开＋Z 全折全展（Req: gt-46ceb0）。"""

    def _snap(self):
        return {"tasks": {
            "a1": dict(trow(disp="main", worker="wa"), project_dir="/u/alpha",
                       created=1.0),
            "a2": dict(trow(disp="wa", worker="wa2"), project_dir="/u/alpha",
                       created=3.0),          # a2 子 a1：组内保持 forest 近序
            "b1": dict(trow(disp="main", worker="wb"), project_dir="/u/beta",
                       created=2.0),
            "n1": dict(trow(), created=9.0),  # 缺 project_dir 归 "?" 组
        }, "chain": ["a1", "a2", "b1", "n1"]}

    def test_group_headers_only_sorted_by_latest_created(self):  # Req: gt-46ceb0
        rows = build_rows(self._snap(), [], now=NOW, group=True)  # 缺省全折叠
        heads = [r for r in rows if r.kind == "group"]
        self.assertEqual([r.tid for r in heads], ["?", "alpha", "beta"])
        self.assertEqual([r.title for r in heads], ["? 1", "alpha 2", "beta 1"])
        self.assertEqual([r.domain for r in heads], ["bucket"] * 3)  # 样式同桶行
        self.assertEqual(task_rows(rows), [])            # 组员行隐藏
        self.assertEqual(len([r for r in rows if r.kind == "bucket"]), 5)  # 桶行恒在

    def test_group_header_z_expands_members(self):  # Req: gt-46ceb0
        rows = build_rows(self._snap(), [], now=NOW, group=True,
                          gexpanded={"alpha"})
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["a1", "a2"])                     # 展开显全组员（DFS 序）
        rows = build_rows(self._snap(), [], now=NOW, group=True)
        self.assertEqual(task_rows(rows), [])              # 缺省再折叠
        heads = [Row("bucket", title="在飞 4", domain="bucket"),
                 Row("group", "alpha", title="alpha 2", domain="bucket")]
        m = model(heads, sel=1, gexpanded=set())
        a = handle_key(m, "z")
        self.assertEqual((a.op, a.task), ("fold", "alpha"))
        self.assertEqual(m["gexpanded"], {"alpha"})
        handle_key(m, "z")
        self.assertEqual(m["gexpanded"], set())            # 再按折叠

    def test_Z_folds_or_expands_all_levels(self):  # Req: gt-46ceb0
        rows = [Row("group", "alpha", title="alpha 1", domain="bucket"),
                Row("task", "t1", 0, "running", "目标", "ses-9", "1m", "", "fly")]
        m = model(rows, sel=1, expanded=set(), gexpanded=set(),
                  tids={"t1", "t2"}, groups={"alpha", "beta"})
        self.assertEqual(handle_key(m, "Z").op, "fold")    # 全折→全展（两层面）
        self.assertEqual(m["gexpanded"], {"alpha", "beta"})
        self.assertEqual(m["expanded"], {"t1", "t2"})
        self.assertEqual(handle_key(m, "Z").op, "fold")    # 有展开→全折
        self.assertEqual((m["gexpanded"], m["expanded"]), (set(), set()))
        m = model(rows, sel=1, expanded={"t1"})            # 仅子树展开也算展开态
        handle_key(m, "Z")
        self.assertEqual((m["gexpanded"], m["expanded"]), (set(), set()))
        self.assertEqual(handle_key(model(rows, sel=1, view="detail"), "Z").op,
                         "noop")                           # 全屏页不折叠

    def test_zero_exit_and_group_bucket_filter_overlap(self):  # Req: gt-46ceb0
        m = model([], sel=0)
        self.assertEqual(handle_key(m, "0").op, "apply")
        self.assertIs(m["proj"], True)
        self.assertEqual(handle_key(m, "0").op, "apply")   # 再按 0 退出分组模式
        self.assertIs(m["proj"], False)
        s = {"tasks": {
            "m1": dict(trow("merged"), project_dir="/u/alpha", created=1.0),
            "r1": dict(trow("running"), project_dir="/u/alpha", created=2.0),
            "m2": dict(trow("merged"), project_dir="/u/beta", created=3.0),
        }, "chain": ["m1", "r1", "m2"]}
        rows = build_rows(s, [], now=NOW, group=True, bucket="已合并")
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["m2", "m1"])                     # AND 叠加穿透组折叠
        self.assertEqual([r.tid for r in rows if r.kind == "group"],
                         ["beta", "alpha"])                # 组头恒在（最新 created 降序）
        rows = build_rows(s, [], filt="r1", now=NOW, group=True)
        self.assertEqual([r.tid for r in task_rows(rows)], ["r1"])  # 文本穿透组折叠
        self.assertEqual(len([r for r in rows if r.kind == "group"]), 2)


class TestSessionLayer(unittest.TestCase):
    """F115 派发会话分组层：forest 根层 ≥2 派发会话按会话分组出头。

    单会话不激活（现状形态）；titles 缺失退 sid 尾 8 位；session_titles
    只读 opencode.db、任何失败降级 {}（板面优先于标题）。
    """

    def test_two_sessions_grouped_with_headers(self):  # Req: F115
        s = {"tasks": {"A": trow(disp="main", worker="wa"),
                       "A1": trow(disp="wa", worker="wa1"),
                       "A2": trow(disp="wa1", worker="wa2"),
                       "B": trow(disp="other", worker="wb")},
             "chain": ["A", "A1", "A2", "B"]}
        rows = build_rows(s, [], now=NOW, expanded={"A", "A1"},
                          titles={"main": "主会话", "other": "外部池"})
        heads = [r for r in rows if r.kind == "session"]
        self.assertEqual([(h.tid, h.domain) for h in heads],
                         [("main", "bucket"), ("other", "bucket")])  # 会话首现序
        self.assertTrue(heads[0].title.startswith("主会话")
                        and heads[0].title.endswith(" 1"))  # 名开头、可见根数结尾
        self.assertEqual({r.tid: r.depth for r in task_rows(rows)},
                         {"A": 1, "A1": 1, "A2": 2, "B": 1})
        # 根 depth+1 挂头下；嵌套保持任务树原深不重挂会话头（A1/A2 不动）

    def test_single_session_not_activated(self):  # Req: F115
        s = snap(A=trow(disp="main", worker="wa"),
                 A1=trow(disp="wa", worker="wa1"))
        rows = build_rows(s, [], now=NOW, expanded={"A"},
                          titles={"main": "主会话"})
        self.assertEqual([r.kind for r in rows if r.kind == "session"], [])
        self.assertEqual([(r.tid, r.depth) for r in task_rows(rows)],
                         [("A", 0), ("A1", 1)])  # 现状形态：无头、根 depth 0

    def test_bucket_view_no_visible_roots_no_header(self):  # Req: F115
        s = {"tasks": {"A": trow("running", disp="main", worker="wa"),
                       "A1": trow("merged", disp="wa", worker="wa1"),
                       "B": trow("merged", disp="other", worker="wb")},
             "chain": ["A", "A1", "B"]}
        rows = build_rows(s, [], now=NOW, bucket="已合并")
        self.assertEqual([r.tid for r in rows if r.kind == "session"],
                         ["other"])  # 无可见根任务的会话整组不出头
        self.assertEqual([r.tid for r in task_rows(rows)],
                         ["A1", "B"])  # 子行照三闸显隐（桶穿透折叠）

    def test_header_counts_visible_roots_not_total(self):  # Req: F115
        s = {"tasks": {"A1": trow("running", disp="main", worker="wa"),
                       "A2": trow("merged", disp="main", worker="wb"),
                       "B": trow("running", disp="other", worker="wc")},
             "chain": ["A1", "A2", "B"]}
        full = build_rows(s, [], now=NOW, titles={"main": "主会话"})
        self.assertTrue(next(r for r in full if r.kind == "session"
                             and r.tid == "main").title.endswith(" 2"))
        fly = build_rows(s, [], now=NOW, bucket="在飞", titles={"main": "主会话"})
        self.assertTrue(next(r for r in fly if r.kind == "session"
                             and r.tid == "main").title.endswith(" 1"))  # 命中其一计 1 非总数

    def test_missing_title_falls_back_to_sid_tail(self):  # Req: F115
        s = snap(S1=trow(disp="ses_xx_abcdefgh"), S2=trow(disp="ses_yy_ijklmnop"))
        heads = [r.title for r in build_rows(s, [], now=NOW)
                 if r.kind == "session"]
        self.assertTrue(heads[0].startswith("abcdefgh"))  # titles 缺失退 sid 尾 8 位
        self.assertTrue(heads[1].startswith("ijklmnop"))

    def test_synth_name_shown_whole(self):  # Req: F115
        self.assertEqual(board_tui._sname("issue-agent", {}), "issue-agent")
        s = snap(S1=trow(disp="issue-agent"), S2=trow(disp="ses_yy_ijklmnop"))
        heads = [r.title for r in build_rows(s, [], now=NOW)
                 if r.kind == "session"]
        self.assertTrue(heads[0].startswith("issue-agent"))  # 合成派发名整显
        self.assertTrue(heads[1].startswith("ijklmnop"))

    def test_synth_real_sid_still_tail8(self):  # Req: F115
        self.assertEqual(board_tui._sname("ses_abcdefgh", {}), "abcdefgh")
        self.assertEqual(board_tui._sname("ses-abcdefgh", {}), "abcdefgh")

    def test_z_on_session_header_folds_members(self):  # Req: F131
        s = {"tasks": {"A": trow(disp="main", worker="wa"),
                       "A1": trow(disp="wa", worker="wa1"),
                       "B": trow(disp="other", worker="wb")},
             "chain": ["A", "A1", "B"]}
        rows = build_rows(s, [], now=NOW, expanded={"A"},
                          titles={"main": "主会话", "other": "外部池"})
        m = model(rows, sel=[r.tid for r in rows].index("main"))
        a = handle_key(m, "z")
        self.assertEqual((a.op, a.task), ("fold", "main"))
        self.assertEqual(m["scollapsed"], {"main"})
        rows2 = build_rows(s, [], now=NOW, expanded={"A"},
                           scollapsed=m["scollapsed"],
                           titles={"main": "主会话", "other": "外部池"})
        self.assertEqual([r.tid for r in task_rows(rows2)], ["B"])  # 折叠藏组员
        self.assertEqual([r.tid for r in rows2 if r.kind == "session"],
                         ["main", "other"])                         # 头恒在
        handle_key(m, "z")
        self.assertEqual(m["scollapsed"], set())                    # 再按展开
        self.assertEqual(handle_key(model(rows, sel=0), "z").op,
                         "noop")            # 桶头行不折叠（会话面同口径）

    def test_session_fold_penetrated_by_filter_and_bucket(self):  # Req: F131
        s = {"tasks": {"A": trow("running", disp="main", worker="wa"),
                       "A1": trow("merged", disp="wa", worker="wa1"),
                       "B": trow("running", disp="other", worker="wb")},
             "chain": ["A", "A1", "B"]}
        rows = build_rows(s, [], filt="a1", now=NOW,
                          scollapsed={"main", "other"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["A1"])  # 文本穿透
        rows = build_rows(s, [], now=NOW, bucket="已合并",
                          scollapsed={"main", "other"})
        self.assertEqual([r.tid for r in task_rows(rows)], ["A1"])  # 桶穿透

    def test_Z_folds_and_expands_sessions(self):  # Req: F131
        rows = [Row("session", "main", title="主会话 1", domain="bucket"),
                Row("task", "t1", 1, "running", "目标", "ses-9", "1m", "", "fly")]
        m = model(rows, sel=0, expanded={"t1"}, sids={"main", "other"})
        handle_key(m, "Z")                       # 有展开→全折（会话面同折）
        self.assertEqual(m["scollapsed"], {"main", "other"})
        m = model(rows, sel=0, gexpanded=set(), sids={"main", "other"},
                  scollapsed={"main", "other"})
        handle_key(m, "Z")                       # 全折→全展（会话面同展）
        self.assertEqual(m["scollapsed"], set())

    def test_synth_title_hit_unchanged(self):  # Req: F115
        self.assertEqual(board_tui._sname("issue-agent",
                                         {"issue-agent": "标题"}), "标题")

    def _db_home(self, with_db):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        if with_db:
            db = home / "opencode" / "opencode.db"
            db.parent.mkdir(parents=True)
            con = sqlite3.connect(str(db))
            con.execute("CREATE TABLE session_v2 (id TEXT PRIMARY KEY,"
                        " title TEXT)")
            con.executemany("INSERT INTO session_v2 VALUES (?, ?)",
                            [("ses_a", "甲会话"), ("ses_b", ""), ("ses_c", None)])
            con.commit()
            con.close()
        return home

    def test_session_titles_reads_db_and_filters_empty(self):  # Req: F115
        home = self._db_home(True)
        with unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(home)}):
            self.assertEqual(
                session_titles({"ses_a", "ses_b", "ses_c", "nope"}),
                {"ses_a": "甲会话"})  # 查得一、空/None 滤除、缺键不在

    def test_session_titles_missing_db_and_empty_sids(self):  # Req: F115
        home = self._db_home(False)
        with unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(home)}):
            self.assertEqual(session_titles({"ses_a"}), {})  # 库不存在返 {} 不抛
            self.assertEqual(session_titles(set()), {})


def _tail_db(rows_msg, rows_part):
    """F170 夹具：tempdir XDG_DATA_HOME＋真库同构 session_message/session_part。"""
    home = Path(tempfile.mkdtemp())
    db = home / "opencode" / "opencode.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(str(db))
    con.execute("CREATE TABLE session_message (id TEXT PRIMARY KEY,"
                " session_id TEXT NOT NULL, type TEXT NOT NULL, seq INTEGER"
                " NOT NULL, time_created INTEGER NOT NULL, time_updated INTEGER"
                " NOT NULL, data TEXT NOT NULL)")
    con.execute("CREATE TABLE session_part (message_id TEXT NOT NULL,"
                " session_id TEXT NOT NULL, ordinal INTEGER NOT NULL, type TEXT"
                " NOT NULL, call_id TEXT, time_created INTEGER NOT NULL,"
                " time_updated INTEGER NOT NULL, data TEXT NOT NULL,"
                " PRIMARY KEY (message_id, ordinal))")
    con.executemany("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)",
                    [(i, "s1", t, s, tc, tc, d) for i, t, s, tc, d in rows_msg])
    con.executemany("INSERT INTO session_part VALUES (?,?,?,?,?,?,?,?)",
                    [(m, "s1", o, t, None, tc, tc, d)
                     for m, o, t, tc, d in rows_part])
    con.commit()
    con.close()
    return home


class _TailDbCase(unittest.TestCase):
    """F170 tail_session 直测基类（tempdir 建库→环境注入→直调，零测试）。"""

    def _tail(self, msgs, parts, limit=40):
        home = _tail_db(msgs, parts)
        self.addCleanup(shutil.rmtree, home, True)
        with unittest.mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(home)}):
            return board_tui.tail_session("s1", limit)


class TestTailSessionParts(_TailDbCase):
    """F170 session_part 主读：text/⚡tool/💭reasoning 渲染＋内联兜底归并。"""

    def test_part_session_renders_all_kinds(self):  # Req: F170
        """纯 part 会话（envelope 空 content）：text/⚡tool/💭reasoning 全显，
        空 reasoning 不出行。"""
        lines = self._tail(
            [("m1", "assistant", 1, 1000, json.dumps({"content": []}))],
            [("m1", 0, "reasoning", 1001, json.dumps({"text": "思考中",
                                                      "native": False})),
             ("m1", 1, "text", 1002, json.dumps({"text": "开工了"})),
             ("m1", 2, "tool", 1003, json.dumps(
                 {"name": "shell", "state": {"status": "pending",
                                             "input": {"command": ["ls", "-la"]}},
                  "executed": False, "id": "c1"})),
             ("m1", 3, "reasoning", 1004, json.dumps({"text": ""}))])
        self.assertTrue(lines)                          # 空降级不触发
        self.assertTrue(any(ln.endswith("开工了") for ln in lines))  # text 整段
        self.assertTrue(any("⚡shell" in ln and "ls" in ln     # command 摘要
                            for ln in lines))
        self.assertEqual([ln for ln in lines if "💭" in ln],
                         [ln for ln in lines if "思考中" in ln])  # 唯一 reasoning
        self.assertEqual(len(lines), 3)                 # 空 reasoning 不出行

    def test_inline_and_parts_merge_by_time(self):  # Req: F170
        """混合会话：内联消息与 part 消息按 time_created 交错，尾段序正确。"""
        lines = self._tail(
            [("mi1", "assistant", 1, 2000,
              json.dumps({"content": [{"type": "text", "text": "内联甲"}]})),
             ("mp1", "assistant", 2, 3000, json.dumps({"content": []})),
             ("mi2", "assistant", 3, 4000,
              json.dumps({"content": [{"type": "text", "text": "内联丙"}]}))],
            [("mp1", 0, "text", 3001, json.dumps({"text": "part 乙"}))])
        self.assertTrue(any("[assistant] 内联甲" in ln for ln in lines))  # [type] 形态
        self.assertTrue(any(ln.endswith("part 乙") and "[" not in ln
                            for ln in lines))                    # part 图标形态
        i = [next(i for i, ln in enumerate(lines) if k in ln)
             for k in ("内联甲", "part 乙", "内联丙")]
        self.assertEqual(i, sorted(i))                 # time_created 升序归并

    def test_limit_keeps_tail_segment(self):  # Req: F170
        """limit 截尾：回尾段 limit 行，更早行被截。"""
        msgs = [(f"m{i}", "assistant", i, 1000 + i,
                 json.dumps({"content": []})) for i in range(5)]
        parts = [(f"m{i}", 0, "text", 2000 + i, json.dumps({"text": f"第{i}行"}))
                 for i in range(5)]
        lines = self._tail(msgs, parts, limit=3)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[-1].endswith("第4行"))    # 尾段＝最新 limit 行
        self.assertFalse(any("第0行" in ln for ln in lines))


class TestTailSessionFreshText(_TailDbCase):
    """F170 窗口病根治：无文本行不吃预算＋行首时间前缀两形态。"""

    def test_buried_latest_text_still_visible_and_last(self):  # Req: F170
        """45 条无文本行（空 content envelope）埋葬后，最新文本仍可见且殿后。"""
        msgs = [(f"m{i}", "assistant", i, 1000 + i,
                 json.dumps({"content": []})) for i in range(45)]
        parts = [("mz", 0, "text", 99999, json.dumps({"text": "最新文本"}))]
        lines = self._tail(
            msgs + [("mz", "assistant", 45, 99998, json.dumps({"content": []}))],
            parts)
        self.assertEqual(len(lines), 1)                # 无文本行不吃文本预算
        self.assertTrue(lines[-1].endswith("最新文本"))  # 最新文本殿后

    def test_time_prefix_same_day_and_older(self):  # Req: F170
        """行首时间前缀两形态：当日 HH:MM:SS、隔日及以上 MM-DD HH:MM。"""
        now_ms = int(time.time() * 1000)
        msgs = [("m1", "assistant", 1, now_ms - 3 * 86400_000,
                 json.dumps({"content": []})),
                ("m2", "assistant", 2, now_ms, json.dumps({"content": []}))]
        parts = [("m1", 0, "text", now_ms - 3 * 86400_000,
                  json.dumps({"text": "三天前"})),
                 ("m2", 0, "text", now_ms, json.dumps({"text": "刚才"}))]
        lines = self._tail(msgs, parts)
        self.assertRegex(lines[0], r"^\d{2}-\d{2} \d{2}:\d{2} ")   # 隔日带日期
        self.assertTrue(lines[0].endswith("三天前"))
        self.assertRegex(lines[1], r"^\d{2}:\d{2}:\d{2} ")          # 当日带秒
        self.assertTrue(lines[1].endswith("刚才"))


class TestDoctorPage(unittest.TestCase):
    def test_stale_candidates_section(self):  # Req: F5
        v = {"age_rank": [["t1", 900.0]], "last_seen_rank": [["t1", 940.0]],
             "stale_candidates": [["t1", 100.0], ["t2", 300.0]], "env": []}
        lines = doctor_page(v, now=NOW)
        head = "---- stale candidates (in-flight >20min idle, up to owner) ----"
        self.assertIn(head, lines)
        i = lines.index(head)
        self.assertEqual(lines[i + 1:i + 3], ["t1  15m", "t2  11m"])  # 最僵在前
        self.assertLess(lines.index("---- last activity (stalest first) ----"), i)
        self.assertEqual(doctor_page({}, now=NOW).count(head), 1)  # 无键也照常渲染空段


class _StubBoard(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if "task" in body:
            out = {"task": trow(), "events": [{"ts": NOW, "actor": "health",
                                               "event": "escalate",
                                               "task": body["task"],
                                               "kind": "quality"}],
                   "done_body": None}
        else:
            out = {"buckets": {}, "forest": ["t1"],
                   "tasks": {"t1": trow()},
                   "events": [{"ts": NOW, "actor": "health",
                               "event": "escalate", "task": "t1",
                               "kind": "quality"}]}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _CancelStub(http.server.BaseHTTPRequestHandler):
    fail = False

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/task_cancel" and self.fail:
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            data = json.dumps({"cancelled": True}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)


class TestDiscover(unittest.TestCase):
    """F158 两形读牌：JSON 形非串/空 token 值带因拒——对齐 CLI F161/F159 ② 口径。"""

    def _home(self, token):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        (home / ".agora").mkdir(parents=True)
        (home / ".agora" / "service.json").write_text(json.dumps({"port": 8080}))
        (home / ".agora" / "root.token").write_text(token + "\n")
        return home

    def test_json_form_rejects_non_string_token(self):  # Req: F161 F158
        for tok in ['{"token": null}', '{"token": 123}', '{"token": ""}',
                    '{"token": {"a": 1}}', '{"token": [1]}']:
            with self.subTest(token=tok):
                with self.assertRaises(ValueError):
                    board_tui.discover(self._home(tok))
        self.assertEqual(  # 收紧不过度：串值形态照取（v2 纯文本同）
            board_tui.discover(self._home("tok-plain"))[1], "tok-plain")
        self.assertEqual(
            board_tui.discover(self._home('{"token": "tok-v3"}'))[1], "tok-v3")


class TestTryCancel(unittest.TestCase):
    def test_cancel_failure_is_not_offline(self):  # Req: F10/F11
        srv = http.server.HTTPServer(("127.0.0.1", 0), _CancelStub)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            self.assertEqual(try_cancel(base, "tok", "t1"),
                             "cancel t1: cancelled=True")
            _CancelStub.fail = True
            bad = try_cancel(base, "tok", "t1")
            self.assertIn("cancel failed", bad)     # 取消失败≠离线
            self.assertNotIn("offline", bad)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_force_payload_and_receipt_texts(self):  # Req: ag-684ca9
        with unittest.mock.patch("board_tui._call",
                                 return_value={"cancelled": 2}) as c:
            self.assertEqual(try_cancel("b", "t", "t1"),
                             "cancel t1: cancelled=2")
            self.assertIs(c.call_args.args[3]["force"], True)  # 探针：base 无此键必红
        with unittest.mock.patch(
                "board_tui._call",
                return_value={"cancelled": 0, "reason": "worker_busy",
                              "hint": "携 force:true 重试"}):
            self.assertEqual(
                try_cancel("b", "t", "t1"),
                "cancel t1: 拒 worker_busy（携 force:true 重试）")
        with unittest.mock.patch("board_tui._call",
                                 return_value={"cancelled": 0}):
            self.assertEqual(try_cancel("b", "t", "t1"), "cancel t1: 拒 noop")
        with unittest.mock.patch("board_tui._call", side_effect=OSError("boom")):
            self.assertIn("cancel failed: ", try_cancel("b", "t", "t1"))


class _NudgeStub(http.server.BaseHTTPRequestHandler):
    """task_nudge 契约桩：success/no_worker 形态直透状态栏。"""
    result = {"nudged": True}

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        _NudgeStub.body = json.loads(self.rfile.read(n) or b"{}")
        data = json.dumps(_NudgeStub.result).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class TestTryNudge(unittest.TestCase):
    def setUp(self):
        _NudgeStub.result = {"nudged": True}  # 类属性复位：前序 TestTryAlarm 残值不串扰

    def test_nudge_status_uses_service_reason(self):  # Req: F73
        srv = http.server.HTTPServer(("127.0.0.1", 0), _NudgeStub)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            self.assertEqual(try_nudge(base, "tok", "t1"),
                             "prompt t1: sent")
            self.assertEqual(_NudgeStub.body, {"task": "t1"})
            self.assertEqual(try_nudge(base, "tok", "t1", "先 check"),
                             "prompt t1: sent")
            self.assertEqual(_NudgeStub.body,
                             {"task": "t1", "body": "先 check"})
            _NudgeStub.result = {"nudged": False, "reason": "no_worker"}
            self.assertEqual(try_nudge(base, "tok", "t1"),
                             "prompt t1: no_worker")
        finally:
            srv.shutdown()
            srv.server_close()


class TestTryAlarm(unittest.TestCase):
    def test_alarm_status_uses_service_reason(self):  # Req: F77
        srv = http.server.HTTPServer(("127.0.0.1", 0), _NudgeStub)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            _NudgeStub.result = {"alarmed": True}
            self.assertEqual(try_alarm(base, "tok", "t1"), "alarm t1: sent")
            self.assertEqual(_NudgeStub.body, {"task": "t1"})
            _NudgeStub.result = {"alarmed": False, "reason": "no_worker"}
            self.assertEqual(try_alarm(base, "tok", "t1"),
                             "alarm t1: no_worker")
        finally:
            srv.shutdown()
            srv.server_close()


class _FlakyBoard(http.server.BaseHTTPRequestHandler):
    """可翻转可用性：alive=False 后 /board 一律 500（err 语义回归用）。"""
    alive = True

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if not _FlakyBoard.alive:
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if "task" in body:
            out = {"task": trow(), "events": [], "done_body": None}
        else:
            out = {"buckets": {}, "forest": ["t1"],
                   "tasks": {"t1": trow()}, "events": []}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _CountingBoard(http.server.BaseHTTPRequestHandler):
    """full view＋明细计数桩：调用形态与次数取证（F48 N+1 根治）。"""
    calls = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        _CountingBoard.calls.append(body)
        if "task" in body:
            out = {"task": trow(), "events": [], "done_body": None}
        else:
            out = {"buckets": {}, "forest": ["t1"],
                   "tasks": {"t1": trow()},
                   "events": [{"ts": NOW, "event": "escalate",
                               "task": "t1", "kind": "quality"}]}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _DetailFailBoard(_CountingBoard):
    """full view 可用、明细恒 500：懒取降级形态取证。"""

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        _DetailFailBoard.calls.append(body)
        if "task" in body:
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = json.dumps({"buckets": {}, "forest": ["t1"],
                           "tasks": {"t1": trow()}, "events": []}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _FlipDetailBoard(http.server.BaseHTTPRequestHandler):
    """F127 桩：明细首访 running、再访 done——进页/r 均取新帧的时序取证。"""
    calls = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        _FlipDetailBoard.calls.append(body)
        if "task" in body:
            first = sum(1 for c in _FlipDetailBoard.calls
                        if "task" in c) == 1
            out = {"task": {**trow(), "state": "running" if first else "done"},
                   "events": [], "done_body": None}
        else:
            out = {"buckets": {}, "forest": ["t1"],
                   "tasks": {"t1": trow()}, "events": []}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _DetailDieBoard(http.server.BaseHTTPRequestHandler):
    """F127 桩：明细首访 200、再访恒 500——进页首取失败必落降级提示。"""
    calls = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        _DetailDieBoard.calls.append(body)
        if "task" in body:
            if sum(1 for c in _DetailDieBoard.calls if "task" in c) > 1:
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            out = {"task": trow(), "events": [], "done_body": None}
        else:
            out = {"buckets": {}, "forest": ["t1"],
                   "tasks": {"t1": trow()}, "events": []}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class _FakeStdscr:
    """run() 无 curses 夹具：录制 addnstr 行，getch 按脚本吐键。"""

    def __init__(self, keys):
        self.lines, self._keys = [], list(keys)

    def getmaxyx(self):
        return 24, 100

    def erase(self):
        self.lines.clear()

    def addnstr(self, y, x, s, w, attr=0):
        self.lines.append((y, s))

    def refresh(self):
        pass

    def timeout(self, ms):
        pass

    def getch(self):
        return self._keys.pop(0) if self._keys else ord("q")


class _FlipStdscr(_FakeStdscr):
    """第 2 次取键后翻转 stub 可用性：首帧 poll 成功、次轮 poll 落败的时序。"""

    def __init__(self, keys, flip):
        super().__init__(keys)
        self._flip, self._n = flip, 0

    def getch(self):
        k = super().getch()
        self._n += 1
        if self._n == 2:
            self._flip()
        return k


class _TinyStdscr(_FakeStdscr):
    """F177 夹具：getmaxyx 按 geom；addnstr 执行 ncurses 行号契约
    （行号不在 [0, rows) 即 addnwstr ERR——Python addnstr 经 waddnwstr 同因）。"""

    def __init__(self, geom):
        super().__init__([])
        self._geom = geom

    def getmaxyx(self):
        return self._geom

    def addnstr(self, y, x, s, w, attr=0):
        if not 0 <= y < self._geom[0]:
            raise RuntimeError(f"addnwstr ERR: row {y} not in [0, {self._geom[0]})")
        super().addnstr(y, x, s, w, attr)


class _OneColStdscr(_FakeStdscr):
    """F188 夹具：1 列窗——n=w-1=0 即 waddnwstr 不限长全串，任何 addnstr 均 ERR。"""

    def __init__(self):
        super().__init__([])

    def getmaxyx(self):
        return 24, 1

    def addnstr(self, y, x, s, w, attr=0):
        raise RuntimeError("addnwstr ERR: write in 1-col window")


class TestRunErrSemantics(unittest.TestCase):
    """err 语义＝轮询离线：缓存帧重建（apply/fold）不得洗掉离线横幅。"""

    def setUp(self):
        # 无头环境跑 run()：桩掉 curses 面（键全 <256，keyname 不可达）
        self._saved = board_tui.curses
        board_tui.curses = types.SimpleNamespace(
            curs_set=lambda n: None, has_colors=lambda: False,
            color_pair=lambda i: 0, keyname=lambda k: b"KEY_NULL",
            A_REVERSE=0, A_DIM=0, A_BOLD=0)

    def tearDown(self):
        board_tui.curses = self._saved

    def test_apply_on_stale_frame_keeps_offline_banner(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), _FlakyBoard)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            _FlakyBoard.alive = True
            keys = [-1,                     # 到点轮询：拉到首帧（成功）
                    -1,                     # 服务翻转后轮询：置 err
                    ord("/"), ord("x"), 13,  # 过滤输入态回车 apply：缓存帧重建
                    ord("q")]
            scr = _FlipStdscr(keys, flip=lambda: setattr(_FlakyBoard, "alive", False))
            run(scr, base, "tok")
            heads = [s for _, s in scr.lines if s.startswith(" agora board")]
            self.assertTrue(heads)
            self.assertIn("offline", heads[-1])  # apply 后横幅仍在：err 只由 poll 清
        finally:
            srv.shutdown()
            srv.server_close()


class TestTinyGeometry(unittest.TestCase):
    """F177 矮窗契约：h≤2 底部提示行不再越界写（addnwstr ERR 不再逃逸）。"""

    def setUp(self):
        # 无头环境直调 draw_board：桩掉 curses 面（同 TestRunErrSemantics）
        self._saved = board_tui.curses
        board_tui.curses = types.SimpleNamespace(
            curs_set=lambda n: None, has_colors=lambda: False,
            color_pair=lambda i: 0, keyname=lambda k: b"KEY_NULL",
            A_REVERSE=0, A_DIM=0, A_BOLD=0)

    def tearDown(self):
        board_tui.curses = self._saved

    def _m(self):  # 最小板面模型（照 selftest() 现形：一桶行＋一任务行）
        return {"rows": [Row("bucket", title="1 fly 1", domain="bucket"),
                         Row("task", "t1", 0, "running", "目标")],
                "sel": 0, "top": 0, "view": "board", "confirm": None,
                "input": None, "buf": "", "filter": "", "expanded": set()}

    def test_two_rows_no_out_of_bounds_write(self):  # Req: F177
        scr = _TinyStdscr((2, 80))
        draw_board(scr, self._m(), "tiny", None)
        self.assertTrue(all(y >= 0 for y, _ in scr.lines))

    def test_three_rows_hint_still_drawn(self):  # Req: F177
        scr = _TinyStdscr((3, 80))
        draw_board(scr, self._m(), "tiny", None)
        self.assertTrue(any(s.startswith(" j/k move") for _, s in scr.lines))


class TestOneColGeometry(unittest.TestCase):
    """F188 单列窗契约：w<2 不写即返——addnwstr ERR 不再逃逸。"""

    def setUp(self):
        # 无头环境直调 draw_board/draw_page：桩掉 curses 面（同 TestTinyGeometry）
        self._saved = board_tui.curses
        board_tui.curses = types.SimpleNamespace(
            curs_set=lambda n: None, has_colors=lambda: False,
            color_pair=lambda i: 0, keyname=lambda k: b"KEY_NULL",
            A_REVERSE=0, A_DIM=0, A_BOLD=0)

    def tearDown(self):
        board_tui.curses = self._saved

    def _m(self):  # 最小板面模型（照 selftest() 现形：一桶行＋一任务行）
        return {"rows": [Row("bucket", title="1 fly 1", domain="bucket"),
                         Row("task", "t1", 0, "running", "目标")],
                "sel": 0, "top": 0, "view": "board", "confirm": None,
                "input": None, "buf": "", "filter": "", "expanded": set()}

    def test_board_one_col_writes_nothing(self):  # Req: F188
        scr = _OneColStdscr()
        draw_board(scr, self._m(), "one-col", None)
        self.assertEqual(scr.lines, [])

    def test_page_one_col_writes_nothing(self):  # Req: F188
        scr = _OneColStdscr()
        draw_page(scr, "detail", ["行1", "行2"])
        self.assertEqual(scr.lines, [])

    def test_two_col_board_still_draws(self):  # Req: F188
        scr = _TinyStdscr((24, 2))
        draw_board(scr, self._m(), "two-col", None)
        self.assertTrue(scr.lines)


class _NoCtlStdscr(_FakeStdscr):
    """F178 契约桩：addnstr 收到含 \n/\r/\t 的正文即抛（一次 addnstr＝一行视觉行）。"""

    def __init__(self):
        super().__init__([])

    def getmaxyx(self):
        return 24, 80

    def addnstr(self, y, x, s, w, attr=0):
        if any(c in s for c in "\n\r\t"):
            raise RuntimeError(f"control char in addnstr line: {s[:40]!r}")
        super().addnstr(y, x, s, w, attr)


class TestFlatPageLines(unittest.TestCase):
    """F178 页行拍平纯函数：拆视觉行＋丢空白段＋tab 展开（Req: F178）。"""

    def test_flat_splits_breaks_drops_blanks_expands_tabs(self):  # Req: F178
        self.assertEqual(_flat(["a\nb", "c\r\nd", "e\rf"]),
                         ["a", "b", "c", "d", "e", "f"])  # \n/\r\n/\r 全拆
        self.assertEqual(_flat(["x\n\n \ny"]), ["x", "y"])  # 空白段丢弃
        self.assertEqual(_flat(["a\tb", "\t中"]), ["a   b", "    中"])  # tab 4 展
        self.assertEqual(_flat(["a\x00b", "\x00"]), ["ab"])  # NUL 剔除（curses 崩）
        self.assertEqual(_flat([123, 4.5]), ["123", "4.5"])  # 非 str 容错


class TestDrawPageFlat(unittest.TestCase):
    """F178 契约：draw_page 渲染前拍平——一次 addnstr＝一行视觉行。"""

    def test_killer_tail_line_flattened(self):  # Req: F178
        scr = _NoCtlStdscr()
        draw_page(scr, "tail", ["x" * 20 + "\n" + "中" * 40], follow=True)
        shown = [s for _, s in scr.lines]
        self.assertIn("x" * 20, shown)      # 拆两视觉行，不整段入桩
        self.assertIn("中" * 40, shown)

    def test_window_slices_count_visual_lines(self):  # Req: F178
        page = [f"ln{i}" for i in range(25)] + ["末段\n新行"]  # 27 视觉行
        scr = _NoCtlStdscr()
        draw_page(scr, "tail", page, follow=True)
        shown = [s for _, s in scr.lines]
        self.assertIn("新行", shown)        # follow＝取末 n 条视觉行
        self.assertNotIn("ln0", shown)
        draw_page(scr, "detail", page, follow=False)
        shown = [s for _, s in scr.lines]
        self.assertIn("ln0", shown)         # 非 follow＝取前 n 条视觉行
        self.assertNotIn("新行", shown)


class TestFullViewLazyDetail(unittest.TestCase):
    """F48 N+1 根治：load_board 单调用；明细进页取新（stub 计数取证）。"""

    def setUp(self):
        # 无头环境跑 run()：桩掉 curses 面（同 TestRunErrSemantics）
        self._saved = board_tui.curses
        board_tui.curses = types.SimpleNamespace(
            curs_set=lambda n: None, has_colors=lambda: False,
            color_pair=lambda i: 0, keyname=lambda k: b"KEY_NULL",
            A_REVERSE=0, A_DIM=0, A_BOLD=0)

    def tearDown(self):
        board_tui.curses = self._saved

    def _serve(self, handler):
        srv = http.server.HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def test_load_board_one_call_no_per_task(self):  # Req: F48
        _CountingBoard.calls = []
        snap, events = load_board(self._serve(_CountingBoard), "tok")
        self.assertEqual(_CountingBoard.calls, [{"view": "full"}])  # 恰 1 次，零逐任务
        self.assertEqual(snap["chain"], ["t1"])
        self.assertEqual(snap["tasks"]["t1"]["state"], "running")
        self.assertEqual([e["kind"] for e in events], ["quality"])

    def test_detail_refetched_on_reentry(self):  # Req: F127
        _CountingBoard.calls = []
        keys = [ord("\r"), ord("h"), ord("\r"), ord("q")]  # 进明细→回→再进同任务→退
        run(_FakeStdscr(keys), self._serve(_CountingBoard), "tok")
        self.assertEqual(_CountingBoard.calls,
                         [{"view": "full"}, {"task": "t1"}, {"task": "t1"}])  # 再进页必取新帧

    def test_r_on_detail_page_refetches_state(self):  # Req: F127
        _FlipDetailBoard.calls = []
        scr = _FakeStdscr([ord("\r"), ord("r"), ord("q")])  # 进明细→r 刷→退
        run(scr, self._serve(_FlipDetailBoard), "tok")
        self.assertTrue(any("state: done" in s for _, s in scr.lines))
        self.assertEqual([c for c in _FlipDetailBoard.calls if "task" in c],
                         [{"task": "t1"}, {"task": "t1"}])

    def test_detail_reentry_fetch_fail_degrades(self):  # Req: F127
        _DetailDieBoard.calls = []
        scr = _FakeStdscr([ord("\r"), ord("\r"), ord("q")])  # 进明细→页内再进同任务（再访 500）→退
        run(scr, self._serve(_DetailDieBoard), "tok")
        self.assertTrue(any("detail unavailable" in s for _, s in scr.lines))

    def test_detail_failure_degrades_to_hint(self):  # Req: F48
        _DetailFailBoard.calls = []
        scr = _FakeStdscr([ord("\r"), ord("q")])
        run(scr, self._serve(_DetailFailBoard), "tok")
        self.assertTrue(any("detail unavailable" in s for _, s in scr.lines))


class TestTailFollow(unittest.TestCase):
    """F131 l tail 持续跟随：进页后轮询到点/r 同帧率取新＋尾端渲染（tail -f）。"""

    def setUp(self):
        # 无头环境跑 run()：桩掉 curses 面（同 TestFullViewLazyDetail）
        self._saved = board_tui.curses
        board_tui.curses = types.SimpleNamespace(
            curs_set=lambda n: None, has_colors=lambda: False,
            color_pair=lambda i: 0, keyname=lambda k: b"KEY_NULL",
            A_REVERSE=0, A_DIM=0, A_BOLD=0)

    def tearDown(self):
        board_tui.curses = self._saved

    def _serve(self, handler):
        srv = http.server.HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def _tail_stub(self, frames):
        calls = []

        def _fake(sid, limit=40):
            calls.append(sid)
            return frames[min(len(calls) - 1, len(frames) - 1)]
        return calls, _fake

    def test_tail_refollows_on_poll(self):  # Req: F131
        calls, fake = self._tail_stub(
            [["[a] 旧进展"], ["[a] 旧进展", "[b] 新进展"]])
        with unittest.mock.patch("board_tui.tail_session", fake):
            scr = _FakeStdscr([ord("l"), -1, ord("q")])  # 进 tail→到点轮询→退
            run(scr, self._serve(_CountingBoard), "tok")
        self.assertEqual(calls, ["w1", "w1"])            # 轮询同帧率取新
        self.assertTrue(any("新进展" in s for _, s in scr.lines))

    def test_tail_r_refetches(self):  # Req: F131
        calls, fake = self._tail_stub(
            [["[a] 旧进展"], ["[a] 旧进展", "[b] 新进展"]])
        with unittest.mock.patch("board_tui.tail_session", fake):
            scr = _FakeStdscr([ord("l"), ord("r"), ord("q")])  # 进 tail→r 刷→退
            run(scr, self._serve(_CountingBoard), "tok")
        self.assertEqual(calls, ["w1", "w1"])            # r 亦取新帧
        self.assertTrue(any("新进展" in s for _, s in scr.lines))

    def test_tail_page_shows_tail_end(self):  # Req: F131
        _, fake = self._tail_stub([[f"ln{i}" for i in range(40)]])
        with unittest.mock.patch("board_tui.tail_session", fake):
            scr = _FakeStdscr([ord("l"), ord("q")])
            run(scr, self._serve(_CountingBoard), "tok")
        shown = [s for _, s in scr.lines]
        self.assertIn("ln39", shown)          # 尾端恒可见（最新进展）
        self.assertNotIn("ln17", shown)       # 24 行屏 22 行窗：显 ln18..ln39


def _drift_stub(title):
    """F168 桩工厂：full 帧带可辨标题；alive=False 后 /board 一律 500。"""
    class H(http.server.BaseHTTPRequestHandler):
        alive = True

        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            self.rfile.read(n)
            if not H.alive:
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            out = {"buckets": {}, "forest": ["t1"],
                   "tasks": {"t1": trow(title=title)}, "events": []}
            data = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    return H


class TestPollSelfHeal(unittest.TestCase):
    """Req: F168 轮询失败重读 service.json 自愈 base——daemon 重启换端口不僵死。"""

    def setUp(self):
        # 无头环境跑 run()：桩掉 curses 面（同 TestRunErrSemantics）
        self._saved = board_tui.curses
        board_tui.curses = types.SimpleNamespace(
            curs_set=lambda n: None, has_colors=lambda: False,
            color_pair=lambda i: 0, keyname=lambda k: b"KEY_NULL",
            A_REVERSE=0, A_DIM=0, A_BOLD=0)

    def tearDown(self):
        board_tui.curses = self._saved

    def _serve(self, handler):
        srv = http.server.HTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def _home_with(self, port):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, True)
        (home / ".agora").mkdir(parents=True)
        (home / ".agora" / "service.json").write_text(json.dumps({"port": port}))
        (home / ".agora" / "root.token").write_text("tok\n")
        return home

    def test_port_drift_heals_base_and_clears_banner(self):  # Req: F168
        old_h, new_h = _drift_stub("漂移前"), _drift_stub("漂移后")
        old_base, new_base = self._serve(old_h), self._serve(new_h)
        home = self._home_with(int(old_base.rsplit(":", 1)[1]))

        def flip():  # daemon 重启换端口：旧端口死＋service.json 已指新端口
            old_h.alive = False
            (home / ".agora" / "service.json").write_text(json.dumps(
                {"port": int(new_base.rsplit(":", 1)[1])}))
        scr = _FlipStdscr([-1, -1, ord("q")], flip=flip)
        run(scr, old_base, "tok", home)
        heads = [s for _, s in scr.lines if s.startswith(" agora board")]
        self.assertTrue(heads)
        self.assertNotIn("offline", heads[-1])  # 换 base 重试成功即清横幅
        self.assertTrue(any("漂移后" in s for _, s in scr.lines))  # 帧来自新端口
        self.assertRegex(heads[-1], r"frame \d{2}:\d{2}:\d{2}")  # 末次成功帧时刻

    def test_no_drift_keeps_offline_banner_and_frame_time(self):  # Req: F168
        h = _drift_stub("目标")
        base = self._serve(h)
        home = self._home_with(int(base.rsplit(":", 1)[1]))  # 端口不变＝真不可达
        scr = _FlipStdscr([-1, -1, ord("q")], flip=lambda: setattr(h, "alive", False))
        run(scr, base, "tok", home)
        heads = [s for _, s in scr.lines if s.startswith(" agora board")]
        self.assertIn("offline", heads[-1])  # 无漂移＝保旧帧＋离线横幅
        self.assertRegex(heads[-1], r"frame \d{2}:\d{2}:\d{2}")  # 陈旧可感知


class _AlarmBoard(http.server.BaseHTTPRequestHandler):
    """F77 run() 夹具：/board 全帧＋/task_alarm 记录请求回执。"""
    calls = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/task_alarm":
            _AlarmBoard.calls.append(body)
            out = {"alarmed": True}
        else:
            out = {"buckets": {}, "forest": ["t1"],
                   "tasks": {"t1": trow()}, "events": []}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class TestRunAlarmKey(unittest.TestCase):
    """F77 `!` 全链：help 行钉死顺序＋alarm 回执进状态栏。"""

    def setUp(self):
        # 无头环境跑 run()：桩掉 curses 面（同 TestRunErrSemantics）
        self._saved = board_tui.curses
        board_tui.curses = types.SimpleNamespace(
            curs_set=lambda n: None, has_colors=lambda: False,
            color_pair=lambda i: 0, keyname=lambda k: b"KEY_NULL",
            A_REVERSE=0, A_DIM=0, A_BOLD=0)

    def tearDown(self):
        board_tui.curses = self._saved

    def test_bang_wires_help_status_and_payload(self):  # Req: F77
        srv = http.server.HTTPServer(("127.0.0.1", 0), _AlarmBoard)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            _AlarmBoard.calls = []
            scr = _FakeStdscr([ord("j"), ord("!"), ord("q")])  # j 越桶头选中 t1
            run(scr, base, "tok")
            self.assertTrue(any("p/P prompt | ! alarm | x cancel" in s
                                for _, s in scr.lines))  # help 行钉死顺序
            self.assertTrue(any("alarm t1: sent" in s for _, s in scr.lines))
            self.assertEqual(_AlarmBoard.calls, [{"task": "t1"}])
        finally:
            srv.shutdown()
            srv.server_close()


class TestSmoke(unittest.TestCase):
    def test_selftest_one_frame_against_stub_agorad(self):  # Req: F10/F5
        srv = http.server.HTTPServer(("127.0.0.1", 0), _StubBoard)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        home = Path(tempfile.mkdtemp())
        mfd, sfd = pty.openpty()  # curses 需真 tty：pty 哑端
        try:
            (home / ".agora").mkdir(parents=True)
            (home / ".agora" / "root.token").write_text("tok-smoke\n")
            (home / ".agora" / "service.json").write_text(
                json.dumps({"port": srv.server_address[1]}))
            env = dict(os.environ, AGORA_HOME=str(home), TERM="xterm",
                       AGORA_BOARD_INTERVAL="1")
            p = subprocess.Popen(
                [sys.executable, str(ROOT / "board_tui.py"), "--selftest"],
                stdin=sfd, stdout=sfd, stderr=subprocess.PIPE, env=env,
                cwd=str(ROOT))
            _, errs = p.communicate(timeout=30)
            out = b""
            while select.select([mfd], [], [], 1.0)[0]:
                try:
                    chunk = os.read(mfd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            self.assertEqual(p.returncode, 0, errs.decode())
            self.assertIn(b"selftest ok", out)
            self.assertIn(b"rows=7", out)  # 5 桶行＋任务行＋升级事件行
        finally:
            srv.shutdown()
            srv.server_close()
            os.close(mfd)
            os.close(sfd)
            shutil.rmtree(home, ignore_errors=True)


class TestOneColPty(unittest.TestCase):
    """F188 pty E2E：1 列窗跑 --selftest 全链不崩（修复前 rc==2）。"""

    def test_selftest_one_col_window_against_stub_agorad(self):  # Req: F188
        srv = http.server.HTTPServer(("127.0.0.1", 0), _StubBoard)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        home = Path(tempfile.mkdtemp())
        mfd, sfd = pty.openpty()  # curses 需真 tty：pty 哑端
        try:
            (home / ".agora").mkdir(parents=True)
            (home / ".agora" / "root.token").write_text("tok-smoke\n")
            (home / ".agora" / "service.json").write_text(
                json.dumps({"port": srv.server_address[1]}))
            fcntl.ioctl(mfd, termios.TIOCSWINSZ,
                        struct.pack("HHHH", 24, 1, 0, 0))  # 1 列窗＝溢出源
            env = dict(os.environ, AGORA_HOME=str(home), TERM="xterm",
                       AGORA_BOARD_INTERVAL="1")
            p = subprocess.Popen(
                [sys.executable, str(ROOT / "board_tui.py"), "--selftest"],
                stdin=sfd, stdout=sfd, stderr=subprocess.PIPE, env=env,
                cwd=str(ROOT))
            _, errs = p.communicate(timeout=30)
            out = b""
            while select.select([mfd], [], [], 1.0)[0]:
                try:
                    chunk = os.read(mfd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                out += chunk
            self.assertEqual(p.returncode, 0, errs.decode())
            self.assertIn(b"selftest ok", out)
        finally:
            srv.shutdown()
            srv.server_close()
            os.close(mfd)
            os.close(sfd)
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
