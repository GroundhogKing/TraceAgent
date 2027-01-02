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
        return heading("正在启动…" if turn["status"] == "运行中" else "此轮没有追踪数据")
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
        if kind == "resource":
            section, name = "技能资源", step["name"]
        elif kind == "skill":
            section, name = "技能", step["name"]
        elif kind == "tool":
            name = step["name"]
            section = "本地工具"
            if name.startswith("MCP · ") and " / " in name:
                section, _, name = name.partition(" / ")
        else:
            section = "执行"
            name = {"model": "模型调用", "local": "本地语义检索"}.get(kind, "离线步骤")
        sections.setdefault(section, {}).setdefault(name, []).append(step)
    parts = []
    ctx = trace.get("context") or {}
    if ctx.get("memories_saved"):
        parts.append(heading(f"已写入 {ctx['memories_saved']} 条全局记忆"))
    if "bm25_hits" in ctx:
        mode = (
            "本地模型缺失，请运行 setup_models.py"
            if ctx.get("embedding_missing")
            else "本地向量推理失败"
            if ctx.get("embedding_failed")
            else f"语义 {ctx['semantic_hits']}"
        )
        count = ctx.get("memory_searches", 1)
        parts.append(heading(f"记忆搜索 {count} 次 · 最近一次 · {mode} · BM25 {ctx['bm25_hits']}"))
    if turn.get("memory_status"):
        parts.append(heading("后台记忆 · " + escape(turn["memory_status"])))
        for attempt in turn.get("memory_traces", []):
            saved = (attempt.get("context") or {}).get("memories_saved")
            if saved is not None:
                parts.append(metric("新增或更新", f"{saved} 条"))
            forgotten = (attempt.get("context") or {}).get("memories_forgotten")
            if forgotten:
                parts.append(metric("超限遗忘", f"{forgotten} 条"))
            total, detail = summary(attempt, False)
            parts.append(metric("后台 Token", total))
            parts.append(heading(detail))
            for step in attempt["steps"]:
                parts.append(metric(escape(step["name"]), duration(step.get("duration"))))
    if ctx.get("memory_error"):
        parts.append(heading("部分记忆处理未完成"))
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
        return heading("暂无执行步骤")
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


BLOCKS = {
    "other": ("其他", "#8996af"),
    "system": ("系统提示", "#6876da"),
    "skill_catalog": ("技能目录", "#557dd4"),
    "skills": ("技能指令", "#18928c"),
    "references": ("技能参考资料", "#286dbc"),
    "assets": ("技能模板", "#b77531"),
    "tools": ("工具定义", "#9480cd"),
    "summary": ("历史摘要", "#269785"),
    "memory": ("全局记忆", "#8861c9"),
    "history": ("近期对话", "#3d92be"),
    "handoff": ("任务交接", "#96724d"),
    "query": ("当前问题", "#4054cd"),
    "work": ("执行记录", "#bc689b"),
    "results": ("工具结果", "#d68b34"),
}


def segments(widths):
    cells = "".join(
        f'<td width="{n}%" bgcolor="{c}" style="font-size:6px">&nbsp;</td>' for n, c in widths if n
    )
    return f'<table width="99%" cellpadding="0" cellspacing="0"><tr>{cells}</tr></table>'


def meter(ratio, color):
    pct = max(0, min(100, round(ratio * 100)))
    return segments([(pct, color), (100 - pct, "#ebeff7")])


def composition(blocks, total):
    widths = []
    used = previous = 0
    for key, count in blocks:
        used += count
        edge = round(100 * used / total)
        widths.append((edge - previous, BLOCKS[key][1]))
        previous = edge
    return segments(widths)


def metric(label, value, color="#354367"):
    return (
        f'<table width="99%" cellspacing="0" cellpadding="0" style="margin-top:5px">'
        f'<tr><td style="font-size:13px;color:#566581">{label}</td>'
        f'<td align="right" style="font-size:13px;font-weight:600;color:{color}">{value}</td></tr></table>'
    )


def request_input(trace, sample):
    """Match a main request to its step, skipping unrelated summary calls."""
    step = sample["step"]
    steps = trace.get("steps", [])
    if 0 < step <= len(steps):
        model = steps[step - 1]
        if model["kind"] == "model" and "input" in model:
            return model["input"], True
    return sample["used"], False


def current_context(trace):
    ctx = trace["context"]
    if "retained" in ctx:
        return ctx["retained"], "会话保留内容 · 本地估算"
    used, actual = request_input(trace, ctx["samples"][-1])
    if ctx.get("pending"):
        source = "接口输入 + 新增内容估算" if actual else "含工具调用 · 本地估算"
        return used + ctx["pending"], source
    return used, "主请求 · 接口返回" if actual else "主请求 · 本地估算"


def context_view(turn, index=-1):
    if turn.get("offline"):
        return heading("离线测试不使用模型上下文。")
    data = (turn.get("trace") or {}).get("context")
    if not data:
        return heading("此轮未记录上下文数据。")
    if not data["samples"]:
        return heading("等待模型请求…" if turn["status"] == "运行中" else "暂无请求快照")
    item = data["samples"][index]
    used, actual = request_input(turn["trace"], item)
    source = "接口返回" if actual else "估算"
    limit = data["limit"]
    ratio = used / limit
    color = "#b64846" if ratio > 1 else "#ad640c" if ratio > 0.8 else "#495bda"
    parts = [
        metric("窗口占用", f"{ratio:.1%}", color),
        f'<p style="margin-top:4px;margin-bottom:6px;font-size:13px;color:{color}">{used:,} / {limit:,}（{source}）</p>',
        meter(ratio, color),
    ]
    if item.get("memories"):
        if "digest_count" in item:
            parts.append(metric("摘要 / 搜索", f"{item['digest_count']} 条 / {item['search_count']} 条"))
        parts.append(metric("全局记忆", f"{item['memories']} 条 · 约 {item['parts']['memory']:,} Token"))
    if not item["step"]:
        parts.append(heading("超出容量，未发送"))
    if item["before"] > item["used"]:
        parts.append(metric("本次压缩（估算）", f"−{item['before'] - item['used']:,}"))
    # Keep the three largest contributions visible and combine the rest.
    blocks = sorted(item["parts"].items(), key=lambda x: -x[1])
    if len(blocks) > 4:
        blocks = blocks[:3] + [("other", sum(n for _, n in blocks[3:]))]
    parts.extend([heading("主要构成 · 估算 Token"), composition(blocks, item["used"])])
    for key, count in blocks:
        title, tint = BLOCKS[key]
        parts.append(metric(f'<span style="color:{tint}">●</span> {title}', f"{count:,}"))
    if data.get("checkpoint"):
        parts.append(heading("已保存任务检查点"))
    return "".join(parts)


def aggregate(turns):
    """Sum time and usage, but compare main-request inputs by peak."""
    traces = [t["trace"] for t in turns if t.get("trace")]
    durations = [t["elapsed"] for t in traces if t.get("elapsed") is not None]
    samples = []
    missing = 0
    by_turn = []
    for n, turn in enumerate(turns, 1):
        if turn.get("offline"):
            continue
        trace = turn.get("trace") or {}
        ctx = trace.get("context")
        if ctx is None:
            missing += 1
        else:
            counts = [request_input(trace, s) for s in ctx["samples"] if s["step"]]
            if counts:
                by_turn.append((n, *max(counts)))
                samples.extend(counts)
    peak, actual = max(samples, default=(None, False))
    return {
        "elapsed": sum(durations) if durations else None,
        "steps": [step for t in traces for step in t["steps"]],
        "missing_time": len(turns) - len(durations),
        "missing_context": missing,
        "missing_usage": sum(not t.get("trace") and not t.get("offline") for t in turns),
        "peak": peak,
        "estimated": not actual,
        "requests": len(samples),
        "by_turn": by_turn,
    }


def all_context(trace):
    if not trace["requests"]:
        return heading("暂无在线请求快照")
    parts = [
        metric("主请求", f"{trace['requests']} 次"),
        heading(
            "各轮峰值 · Token" + ("（≈ 为估算）" if any(not a for _, _, a in trace["by_turn"]) else "")
        ),
    ]
    for n, value, actual in trace["by_turn"]:
        prefix = "" if actual else "≈ "
        parts.append(metric(f"第 {n} 轮", f"{prefix}{value:,}"))
        parts.append(meter(value / max(1, trace["peak"]), "#697be3"))
    return "".join(parts)


def all_steps(turns):
    return "".join(heading(f"第 {i} 轮") + timeline(t) for i, t in enumerate(turns, 1))
