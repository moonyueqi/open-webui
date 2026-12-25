"""ec_situation_tool 选图逻辑测试。

只覆盖纯函数部分（文件名解析、起报时次定位、时效换算、选图预算分配），
不依赖 open-webui 运行时，也不需要真的调用视觉模型。

测试目录用真实样例的**文件名**在临时目录里搭一棵零字节的目录树，
既能验证命名约定，又不用拷贝上百张 PNG。

跑法：
    cd sz_tools/tools_python
    python tests/test_ec_situation_tool.py
"""

import os
import sys
import shutil
import tempfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ec_situation_tool import (  # noqa: E402
    MAX_LEAD,
    PlanError,
    build_plan,
    index_run,
    latest_run_utc,
    parse_chart_filename,
    pick_frames,
    run_dir,
    snap_lead,
)


# 样例数据的起报日期与时次（test/sample_data/20260729 下有 00UTC 与 12UTC 两个时次）
SAMPLE_DATE = "20260729"
MAP_PRODUCTS = ["850wind_500gh", "850rh", "tp3h"]
STATION_PRODUCTS = ["t_pre_3h", "10uv_by_3h"]

_failures: list[str] = []


def check(cond: bool, msg: str) -> None:
    if cond:
        print(f"  [ok] {msg}")
    else:
        print(f"  [FAIL] {msg}")
        _failures.append(msg)


def make_tree(root: str, runs: dict[str, list[int]], station_runs: list[str]) -> None:
    """在 root 下按 {Y}/{ymd}/ 结构生成零字节图片文件。

    runs: {"2026072900": [0, 3, ..., 72], ...}  每个起报时次要生成的形势图时效
    station_runs: 要生成单站时序图的起报时次列表
    """
    d = os.path.join(root, SAMPLE_DATE[:4], SAMPLE_DATE)
    os.makedirs(d, exist_ok=True)
    for run, leads in runs.items():
        for product in MAP_PRODUCTS:
            for lead in leads:
                open(os.path.join(d, f"{product}_{run}UTC_F{lead:02d}.png"), "w").close()
    for run in station_runs:
        for product in STATION_PRODUCTS:
            open(os.path.join(d, f"{product}_{run}UTC.png"), "w").close()


def full_tree(root: str) -> None:
    """两个时次都完整出图的正常情况。"""
    leads = list(range(0, MAX_LEAD + 1, 3))
    make_tree(root, {"2026072900": leads, "2026072912": leads}, ["2026072900", "2026072912"])


def test_parse_filename() -> None:
    print("\n== 文件名解析 ==")

    got = parse_chart_filename("850wind_500gh_2026072900UTC_F24.png")
    check(
        got == ("850wind_500gh", datetime(2026, 7, 29, 0), 24),
        f"形势图带时效解析正确：{got}",
    )

    got = parse_chart_filename("tp3h_2026072912UTC_F00.png")
    check(got == ("tp3h", datetime(2026, 7, 29, 12), 0), f"F00 解析为 0 而非 None：{got}")

    got = parse_chart_filename("t_pre_3h_2026072900UTC.png")
    check(
        got == ("t_pre_3h", datetime(2026, 7, 29, 0), None),
        f"单站图无时效后缀，lead 为 None：{got}",
    )

    got = parse_chart_filename("10uv_by_3h_2026072912UTC.png")
    check(
        got == ("10uv_by_3h", datetime(2026, 7, 29, 12), None),
        f"产品名以数字开头也能解析：{got}",
    )

    check(parse_chart_filename("readme.txt") is None, "不认识的文件名返回 None")
    check(parse_chart_filename("tp3h_20260729UTC_F24.png") is None, "起报时次位数不对返回 None")


def test_time_math() -> None:
    print("\n== 起报时次与时效换算 ==")

    # 北京时 21:00 → UTC 13:00 → 向下取整到 12 UTC
    check(
        latest_run_utc(datetime(2026, 7, 29, 21, 30)) == datetime(2026, 7, 29, 12),
        "北京时 21:30 对应最新起报为 2026-07-29 12UTC（北京时 20 时）",
    )
    # 北京时 09:00 → UTC 01:00 → 向下取整到 00 UTC
    check(
        latest_run_utc(datetime(2026, 7, 29, 9, 0)) == datetime(2026, 7, 29, 0),
        "北京时 09:00 对应最新起报为 2026-07-29 00UTC（北京时 08 时）",
    )
    # 北京时 03:00 → UTC 前一天 19:00 → 向下取整到前一天 12 UTC
    check(
        latest_run_utc(datetime(2026, 7, 30, 3, 0)) == datetime(2026, 7, 29, 12),
        "北京时次日 03:00 仍落在前一天 12UTC 起报",
    )

    check(snap_lead(25) == 24, "25 小时吸附到 24 档")
    check(snap_lead(26) == 27, "26 小时吸附到 27 档")
    check(snap_lead(1) == 0, "1 小时吸附到 0 档")
    check(snap_lead(-2) == 0, "负时效被夹到 0")

    check(pick_frames(12, 24, 10) == [12, 15, 18, 21, 24], "帧数未超限时全取")
    picked = pick_frames(0, 72, 5)
    check(
        len(picked) == 5 and picked[0] == 0 and picked[-1] == 72,
        f"抽稀后保留首尾且帧数正确：{picked}",
    )


def test_index_and_dir() -> None:
    print("\n== 目录索引 ==")
    root = tempfile.mkdtemp(prefix="ec_test_")
    try:
        full_tree(root)
        run = datetime(2026, 7, 29, 0)

        expect_dir = os.path.join(root, "2026", "20260729")
        check(run_dir(root, run) == expect_dir, "目录按 年/年月日 两层拼接")

        idx = index_run(root, run)
        check(
            len(idx) == len(MAP_PRODUCTS) * 25 + len(STATION_PRODUCTS),
            f"00UTC 时次索引到 {len(idx)} 个文件（期望 77）",
        )
        check(("tp3h", 24) in idx, "索引里能按 (产品, 时效) 命中形势图")
        check(("t_pre_3h", None) in idx, "索引里能按 (产品, None) 命中单站图")
        check(
            ("tp3h", 24) in idx and "2026072900UTC" in idx[("tp3h", 24)],
            "同目录下混着两个时次时只收当前时次的文件",
        )

        check(index_run(root, datetime(2026, 1, 1, 0)) == {}, "目录不存在时返回空索引")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_plan_single_time() -> None:
    print("\n== 选图：单一时刻 ==")
    root = tempfile.mkdtemp(prefix="ec_test_")
    try:
        full_tree(root)
        now = datetime(2026, 7, 29, 21, 0)  # 北京时，20 时那次起报已出图

        plan = build_plan(
            base_dir=root, now_dt=now, future_hours=24, window_hours=0,
            max_images=12, max_lookback_runs=4,
        )

        check(plan.run_utc == datetime(2026, 7, 29, 12), "命中最新的 12UTC 起报")
        check(plan.runs_back == 0, "无需回退时次")
        # 目标 07-30 21:00，起报北京时 07-29 20:00 → 25 小时 → 吸附到 24
        check(plan.lead == 24, f"时效吸附到 +24h（实际 {plan.lead}）")
        check(not plan.is_window, "未传 window_hours 时按单一时刻处理")
        check(len(plan.picks) == 5, f"单一时刻取 5 张图（实际 {len(plan.picks)}）")
        check(plan.missing == [], f"无缺图（实际 {plan.missing}）")

        products = [p.product for p in plan.picks]
        check(
            products == ["850wind_500gh", "850rh", "tp3h", "t_pre_3h", "10uv_by_3h"],
            f"图序为 形势→湿度→降水→单站（实际 {products}）",
        )
        check(
            all(p.lead == 24 for p in plan.picks if p.lead is not None),
            "三张形势图都取同一时效",
        )
        check(
            plan.valid_bjt(plan.lead) == datetime(2026, 7, 30, 20),
            f"有效时刻为北京时 07-30 20 时（实际 {plan.valid_bjt(plan.lead)}）",
        )

        station = [p for p in plan.picks if p.lead is None]
        check(len(station) == 2 and all(p.valid_bjt is None for p in station), "单站图无有效时刻")
        check("+24h" in plan.picks[0].label(), f"图序说明含时效：{plan.picks[0].label()}")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_plan_window() -> None:
    print("\n== 选图：时段分析 ==")
    root = tempfile.mkdtemp(prefix="ec_test_")
    try:
        full_tree(root)
        now = datetime(2026, 7, 29, 21, 0)

        plan = build_plan(
            base_dir=root, now_dt=now, future_hours=12, window_hours=24,
            max_images=12, max_lookback_runs=4,
        )

        check(plan.is_window, "传了 window_hours 时按时段处理")
        check(plan.lead == 12 and plan.lead_end == 36, f"时段为 +12h~+36h（实际 +{plan.lead}h~+{plan.lead_end}h）")
        check(len(plan.picks) <= 12, f"总张数不超过 max_images（实际 {len(plan.picks)}）")

        precip_leads = sorted(p.lead for p in plan.picks if p.product == "tp3h")
        check(len(precip_leads) >= 4, f"时段内多取降水帧（实际 {len(precip_leads)} 帧：{precip_leads}）")
        check(
            precip_leads[0] == 12 and precip_leads[-1] == 36,
            f"降水帧覆盖时段首尾（实际 {precip_leads[0]}~{precip_leads[-1]}）",
        )

        synoptic_leads = sorted(p.lead for p in plan.picks if p.product == "850wind_500gh")
        check(
            synoptic_leads == [12, 36],
            f"形势图取时段首尾两帧（实际 {synoptic_leads}）",
        )

        station = [p for p in plan.picks if p.lead is None]
        check(len(station) == 2, "时段分析仍保留两张单站图")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_plan_budget() -> None:
    print("\n== 选图：预算上限 ==")
    root = tempfile.mkdtemp(prefix="ec_test_")
    try:
        full_tree(root)
        now = datetime(2026, 7, 29, 21, 0)

        plan = build_plan(
            base_dir=root, now_dt=now, future_hours=0, window_hours=72,
            max_images=6, max_lookback_runs=4,
        )
        check(len(plan.picks) <= 6, f"极窄预算下也不超限（实际 {len(plan.picks)}）")
        check(
            len([p for p in plan.picks if p.lead is None]) == 2,
            "预算紧张时优先保住两张单站图",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_fallback_to_older_run() -> None:
    print("\n== 回退：最新时次出图不全 ==")
    root = tempfile.mkdtemp(prefix="ec_test_")
    try:
        # 12UTC 刚起报，只写到 +12h；00UTC 完整
        make_tree(
            root,
            {
                "2026072900": list(range(0, MAX_LEAD + 1, 3)),
                "2026072912": [0, 3, 6, 9, 12],
            },
            ["2026072900", "2026072912"],
        )
        now = datetime(2026, 7, 29, 21, 0)

        plan = build_plan(
            base_dir=root, now_dt=now, future_hours=24, window_hours=0,
            max_images=12, max_lookback_runs=4,
        )
        check(plan.run_utc == datetime(2026, 7, 29, 0), "回退到 00UTC 起报")
        check(plan.runs_back == 1, "记录回退了 1 个时次")
        # 目标 07-30 21:00，起报北京时 07-29 08:00 → 37 小时 → 吸附到 36
        check(plan.lead == 36, f"回退后时效相应变长到 +36h（实际 +{plan.lead}h）")
        check(
            plan.valid_bjt(plan.lead) == datetime(2026, 7, 30, 20),
            "回退后有效时刻仍指向同一个目标时刻",
        )
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_errors() -> None:
    print("\n== 错误分支 ==")
    root = tempfile.mkdtemp(prefix="ec_test_")
    try:
        full_tree(root)
        now = datetime(2026, 7, 29, 21, 0)

        try:
            build_plan(
                base_dir=root, now_dt=now, future_hours=100, window_hours=0,
                max_images=12, max_lookback_runs=4,
            )
            check(False, "超出 72 小时时效应当报错")
        except PlanError as e:
            check("时效上限" in str(e), f"超时效报错文案可读：{e}")

        empty = tempfile.mkdtemp(prefix="ec_empty_")
        try:
            build_plan(
                base_dir=empty, now_dt=now, future_hours=24, window_hours=0,
                max_images=12, max_lookback_runs=4,
            )
            check(False, "空目录应当报错")
        except PlanError as e:
            check("回溯" in str(e), f"空目录报错文案可读：{e}")
        finally:
            shutil.rmtree(empty, ignore_errors=True)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_real_sample_names() -> None:
    """用仓库里真实的样例文件名跑一遍解析，防止命名约定理解偏差。"""
    print("\n== 真实样例文件名 ==")
    here = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(here)))
    sample_dir = os.path.join(repo_root, "test", "sample_data", SAMPLE_DATE)

    if not os.path.isdir(sample_dir):
        print(f"  [skip] 样例目录不存在：{sample_dir}")
        return

    names = [n for n in os.listdir(sample_dir) if n.lower().endswith(".png")]
    parsed = [(n, parse_chart_filename(n)) for n in names]
    bad = [n for n, p in parsed if p is None]
    check(not bad, f"全部 {len(names)} 个真实文件名都能解析（失败：{bad[:3]}）")

    products = {p[0] for _, p in parsed if p}
    check(
        products == set(MAP_PRODUCTS) | set(STATION_PRODUCTS),
        f"解析出的产品集合与预期一致：{sorted(products)}",
    )

    runs = {p[1] for _, p in parsed if p}
    check(
        runs == {datetime(2026, 7, 29, 0), datetime(2026, 7, 29, 12)},
        f"解析出两个起报时次：{sorted(runs)}",
    )

    leads = {p[2] for _, p in parsed if p and p[0] == "tp3h"}
    check(
        leads == set(range(0, MAX_LEAD + 1, 3)),
        f"降水图时效为 0~72 逐 3 小时（共 {len(leads)} 档）",
    )


def main() -> int:
    test_parse_filename()
    test_time_math()
    test_index_and_dir()
    test_plan_single_time()
    test_plan_window()
    test_plan_budget()
    test_fallback_to_older_run()
    test_errors()
    test_real_sample_names()

    print("\n" + "=" * 60)
    if _failures:
        print(f"失败 {len(_failures)} 项：")
        for f in _failures:
            print(f"  - {f}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
