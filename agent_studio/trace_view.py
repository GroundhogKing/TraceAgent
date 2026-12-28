"""Formatting helpers for the workbench trace pane."""

from html import escape


def duration(ms):
    if ms is None:
        return "—"
    if ms < 1:
        return "<1 ms"
    if ms < 1000:
        return f"{ms:.0f} ms"
    return f"{ms / 1000:.2f} s"


def summary(trace, offline):
    if not trace:
        return "—", ""
    if offline:
        return "0", "离线测试 · 无模型请求"
    calls = [step for step in trace["steps"] if step["kind"] == "model"]
    if not calls:
        return "—", "暂无模型调用"
    reported = [s for s in calls if "total" in s]
    if not reported:
        return "—", "等待用量" if calls[-1]["status"] == "运行中" else "未返回用量"
    total = sum(s["total"] for s in reported)
    if len(reported) < len(calls):
        return f"{total:,}", f"部分用量 · 已统计 {len(reported)}/{len(calls)} 次"
    if all("input" in s and "output" in s for s in calls):
        return f"{total:,}", (
            f"输入 {sum(s['input'] for s in calls):,}  ·  输出 {sum(s['output'] for s in calls):,}"
        )
    return f"{total:,}", f"合计 {len(calls)} 次模型调用"


def token_chart(trace, text):
    """Only compare input/output when the entire turn has a known breakdown."""
    calls = [s for s in trace["steps"] if s["kind"] == "model"] if trace else []
    if not calls or any("input" not in s or "output" not in s for s in calls):
        return escape(text)
    incoming = sum(s["input"] for s in calls)
    outgoing = sum(s["output"] for s in calls)
    if not incoming + outgoing:
        return escape(text)
    share = round(100 * incoming / (incoming + outgoing))
    if incoming and outgoing:
        share = min(99, max(1, share))
    cells = "".join(
        f'<td width="{pct}%" bgcolor="{color}" style="font-size:5px">&nbsp;</td>'
        for pct, color in ((share, "#586be3"), (100 - share, "#25a590"))
        if pct
    )
    return (
        f'<table width="100%" cellspacing="0" cellpadding="0"><tr>{cells}</tr></table>'
        f'<p style="margin-top:5px;font-size:12px"><span style="color:#4154c6">● 输入 {incoming:,}</span>'
        f'　<span style="color:#127961">● 输出 {outgoing:,}</span></p>'
    )


def timeline(turn):
    trace = turn.get("trace")
    parts = []
    if trace:
        steps = trace["steps"]
        for i, step in enumerate(steps, 1):
            state = step["status"]
            if state == "运行中":
                state = turn["status"]
            color = {
                "已完成": "#168368",
                "运行中": "#495ada",
                "已暂停": "#a96a0d",
                "正在暂停": "#a96a0d",
                "已停止": "#687894",
            }.get(state, "#bd425d")
            kind = step["kind"]
            name = {"model": "模型", "tool": "工具", "offline": "离线"}[kind]
            elapsed = step.get("duration")
            parts.append(
                f"<p style='margin-top:12px;color:#687894;font-size:12px'>"
                f"{i:02}　{name}　<span style='color:{color}'>● {escape(state)}</span></p>"
                f"<p style='margin-top:3px;font-weight:600'>{escape(step['name'])}</p>"
            )
            if elapsed is not None:
                pct = max(1, min(100, round(100 * elapsed / max(trace["elapsed"], 0.001))))
                bar = "#586be3" if kind != "tool" else "#25a590"
                parts.append(
                    f'<table width="100%" cellspacing="0" cellpadding="0"><tr>'
                    f'<td width="{pct}%" bgcolor="{bar}" style="font-size:4px">&nbsp;</td>'
                    + ('<td bgcolor="#edf0f8" style="font-size:4px">&nbsp;</td>' if pct < 100 else "")
                    + "</tr></table>"
                )
                detail = escape(duration(elapsed))
                if kind == "model":
                    detail += f"　{step['total']:,} Token" if "total" in step else "　用量未知"
                parts.append(f"<p style='color:#596986;font-size:12px;margin-top:3px'>{detail}</p>")
    elif turn.get("status") != "运行中":
        parts.append("<p style='color:#687894'>此轮未记录耗时与用量</p>")
    if turn["log"]:
        parts.append("<p style='font-weight:600;margin-top:18px'>执行日志</p>")
        for text in turn["log"]:
            if text:
                title, _, body = text.partition(chr(10))
                parts.append(f"<p style='color:#4c5ce0;margin-top:10px'>{escape(title)}</p>")
                if body:
                    parts.append(f"<p style='color:#65718b;white-space:pre-wrap'>{escape(body)}</p>")
    return "".join(parts)
