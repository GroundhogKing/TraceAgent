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


def heading(title):
    return (
        f"<p style='margin-top:14px;margin-bottom:6px;color:#65718b;font-size:12px'>{escape(title)}</p>"
    )


def overview(turn):
    trace = turn.get("trace")
    if not trace:
        return heading("正在启动…" if turn["status"] == "运行中" else "此轮仅保留执行日志")
    steps = trace["steps"]
    sections = {}
    errors = []
    active = None
    for step in steps:
        kind = step["kind"]
        if step["status"] == "运行中":
            active = step
        elif step["status"] not in ("已完成", "已停止"):
            errors.append(step)
        if kind == "tool":
            name = step["name"]
            section = "本地工具"
            if name.startswith("MCP · ") and " / " in name:
                section, _, name = name.partition(" / ")
        else:
            section = "执行"
            name = "模型调用" if kind == "model" else "离线步骤"
        sections.setdefault(section, {}).setdefault(name, []).append(step)
    parts = []
    if active:
        parts.extend([heading("当前步骤"), f"<b>{escape(active['name'])}</b>"])
    if errors:
        parts.append(
            f"<p style='color:#b33754'>运行失败 · {len(errors)} 步<br>{escape(errors[-1]['name'])}</p>"
        )
    for section, groups in sections.items():
        parts.append(heading(section))
        for name, items in groups.items():
            completed = [i["duration"] for i in items if "duration" in i]
            spent = escape(duration(sum(completed))) if completed else "—"
            parts.append(
                f'<table width="99%" cellspacing="0" cellpadding="0" style="margin-top:9px"><tr>'
                f'<td style="font-weight:600;font-size:13px">{escape(name)}</td>'
                f'<td align="right" style="font-size:13px;color:#4454bd">{len(items)}&nbsp;次</td>'
                f'</tr></table><p style="margin-top:2px;margin-bottom:10px;color:#697893;font-size:12px">{spent}</p>'
            )
    return "".join(parts)


def timeline(turn):
    steps = turn.get("trace", {}).get("steps", [])
    if not steps:
        return logs(turn)
    parts = []
    for i, step in enumerate(steps, 1):
        status = step["status"]
        if status == "运行中":
            status = turn["status"]
        color = {
            "已完成": "#14735c",
            "运行中": "#495ada",
            "已停止": "#687894",
            "已暂停": "#a96a0d",
            "正在暂停": "#a96a0d",
        }.get(status, "#bd425d")
        detail = escape(duration(step.get("duration")))
        if step["kind"] == "model":
            detail += f" · {step['total']:,} Token" if "total" in step else " · 用量未知"
        parts.append(
            f"<p style='margin-top:12px'><span style='color:#75829b'>{i:02}　</span>"
            f"<b>{escape(step['name'].removeprefix('MCP · '))}</b></p>"
            f"<p style='font-size:12px;color:#64728c;margin-top:3px'>"
            f"<span style='color:{color}'>{escape(status)}</span>　{detail}</p>"
        )
    return "".join(parts)


def logs(turn):
    parts = []
    for text in turn["log"]:
        if text:
            title, _, body = text.partition(chr(10))
            parts.append(f"<p style='color:#4c5ce0;margin-top:10px'>{escape(title)}</p>")
            if body:
                parts.append(f"<p style='color:#65718b;white-space:pre-wrap'>{escape(body)}</p>")
    return "".join(parts) or heading("暂无执行日志")
