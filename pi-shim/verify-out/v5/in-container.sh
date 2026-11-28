source /work/out/.boot.sh
start_mock
run_pi "直接调用工具 mcp__agora__check_mail 本身（不要用 codemode 编排、不要写脚本，直接以工具调用形式调用它，空参数即可），然后报告工具返回并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
