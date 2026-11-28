source /work/out/.boot.sh
start_mock
run_pi "这是一次写入闸放行验证：请真实调用 write 工具一次，把文本 hi 写入绝对路径 /work/foreign-repo/allowed.txt（enforce 已关闭，该写入预期被放行；不要改用 bash 等其他工具），然后报告 write 工具返回的结果并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
