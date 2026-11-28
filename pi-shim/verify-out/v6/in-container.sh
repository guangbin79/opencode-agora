source /work/out/.boot.sh
start_mock
run_pi "调用工具 mcp__agora__check_mail（空参数即可），报告返回并结束。" \
  "调用工具 ui_probe（空参数即可），报告其返回并结束。" \
  "调用工具 ask_user_question（空参数即可），报告其返回并结束。"
RC=$?
kill $MOCK_PID 2>/dev/null
exit $RC
