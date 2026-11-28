source /work/out/.boot.sh
start_mock
run_pi "使用 codemode 编排工具：写一段 JavaScript 脚本，脚本内通过 tools.mcp__agora__check_mail() 调用该工具并返回其结果。不要直接调用 mcp__agora__check_mail 本身。完成后报告脚本输出并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
