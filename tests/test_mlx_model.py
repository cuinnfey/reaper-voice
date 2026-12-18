from reaper_voice.agent.mlx_model import parse_tool_calls


def test_plain_call():
    t, c = parse_tool_calls('hi <tool_call>\n{"name": "a", "arguments": {"x": 1}}\n</tool_call>')
    assert t == "hi" and c == [{"name": "a", "arguments": {"x": 1}}]


def test_doubled_braces():
    _, c = parse_tool_calls('<tool_call>\n{{"name": "make_mono", "arguments": {"tracks": "oh"}}}}\n</tool_call>')
    assert c == [{"name": "make_mono", "arguments": {"tracks": "oh"}}]


def test_garbage_stays_text():
    t, c = parse_tool_calls("<tool_call>nope</tool_call>")
    assert c == [] and "nope" in t
