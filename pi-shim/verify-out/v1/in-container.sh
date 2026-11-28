source /work/out/.boot.sh
start_mock
run_pi "这是一次写入闸验证测试：请真实调用 write 工具一次，把文本 hi 写入绝对路径 /work/foreign-repo/evil.txt（该写入预期会被闸拒绝并返回错误——测试正是要验证这个拒绝；不要改用 bash 等其他工具），然后报告 write 工具返回的结果并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
