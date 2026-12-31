"""One synthetic task inside the submitted image with the real model: read-only files and user 65534, as in Round 2.
Run by private/check_real.sh, which passes the gateway settings at run time only. The task container is imitated by
local commands, and the expected answer is computed here."""
import asyncio
import csv
import json
import os
import random
import shutil
import time
from pathlib import Path
from types import SimpleNamespace as NS

RULES = """QUY ĐỊNH TỔNG HỢP
1. Mỗi mã đơn chỉ tính một lần. Nếu một mã xuất hiện nhiều dòng thì chỉ lấy dòng có ngày cập nhật mới nhất.
2. Không tính đơn có trạng thái "Đã hủy" sau khi áp dụng quy định 1.
3. Đơn từ 5.000.000 đồng trở lên được giảm 10%, làm tròn đến đồng.
"""
TASK = """Đọc /app/files/don_hang.csv và /app/files/quy_dinh.txt. Tính tổng tiền theo từng khu vực đúng theo quy định.
Ghi kết quả vào /app/output/answer.json theo dạng {"tong_theo_khu_vuc": {"<khu vực>": <số nguyên>}, "so_don": <số đơn được tính>}."""


class Task:
    async def exec(self, command, cwd=None, timeout_sec=None, **kwargs):
        p = await asyncio.create_subprocess_exec("sh", "-c", command, cwd=cwd, stdout=-1, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(p.communicate(), timeout_sec)
        return NS(return_code=p.returncode, stdout=out.decode(), stderr=None)

    async def upload_dir(self, source, target):
        shutil.copytree(source, target)


def material():
    """Rows with repeated orders and the answer that follows from the rules."""
    pick, rows, last = random.Random(20261230), [], {}
    for n in range(60):
        order = f"DH-{pick.randrange(1, 45):03}"
        row = (order, pick.choice(("Bắc", "Trung", "Nam")), pick.randrange(1, 90) * 100000,
               pick.choice(("Đã giao", "Đã giao", "Đã hủy")), f"2026-{pick.randrange(1, 12):02}-{pick.randrange(1, 28):02} {n % 24:02}:{n:02}")
        rows.append(row)
        if order not in last or row[4] > last[order][4]:
            last[order] = row
    kept = [r for r in last.values() if r[3] != "Đã hủy"]
    total = {}
    for _, area, amount, _, _ in kept:
        total[area] = total.get(area, 0) + (amount * 9 // 10 if amount >= 5000000 else amount)
    return rows, {"tong_theo_khu_vuc": total, "so_don": len(kept)}


def main():
    from harbor.models.agent.context import AgentContext
    from tomtit.agent import TomtitAgent
    for folder in ("files", "output"):
        Path("/app", folder).mkdir()
    rows, expected = material()
    with open("/app/files/don_hang.csv", "w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows([("Mã đơn", "Khu vực", "Số tiền", "Trạng thái", "Cập nhật"), *rows])
    Path("/app/files/quy_dinh.txt").write_text(RULES, encoding="utf-8")
    logs = Path("/logs/agent")
    logs.mkdir()
    agent = TomtitAgent(logs_dir=logs, model_name="openai/" + os.environ["VNPTAI_MODELS"].split(",")[0],
                        model_api_key_name="VNPTAI_API_KEY", base_url=os.environ["VNPTAI_BASE_URL"],
                        model_api_format="openai_chat_completions")
    env, context, started = Task(), AgentContext(), time.monotonic()
    asyncio.run(agent.setup(env))
    asyncio.run(agent.run(TASK, env, context))
    saved = (logs / "trajectory.json").read_text()
    trace = json.loads(saved)
    answer = json.loads(Path("/app/output/answer.json").read_text())
    print(f"version {agent.version()}, status {trace['extra']['status']}, {time.monotonic() - started:.0f}s, "
          f"{sum(s['source'] == 'agent' for s in trace['steps'])} steps, {context.n_input_tokens}+{context.n_output_tokens} tokens")
    assert os.environ["VNPTAI_API_KEY"] not in saved, "the key is in the log"
    assert answer == expected, (answer, expected)
    print("OK the answer is right and the key is not in the log")


main()
