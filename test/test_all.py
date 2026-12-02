# test_all.py —— AOT vs 解释器 输出一致性回归
# 用法：python test_all.py   （在 test 目录下运行，或任意目录均可）
#
# 对 test1.ecl ～ test14.ecl：
#   - 普通用例：compile 出 exe → 跑 exe；再 `ecl.py run` 同一份源码；
#     两份 stdout 必须逐字节相同，且进程都正常退出。
#   - 负例（test11/test12）：它们【故意编译失败】，这里断言编译确实失败，
#     并且报错信息里含约定的文本。
#
# 说明：能同时跑解释器和 AOT 的前提是测试类同时实现了 __exec__ 和 __asm__
#       （解释执行走 __exec__，AOT 走 __asm__ 内联）。

import os
import subprocess
import sys

ECL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ecl.py")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "temp")

# 预期编译失败的用例：编号 -> 报错里必须出现的文本
EXPECT_COMPILE_FAIL = {
    11: "期望 str，但得到 int",      # 检查器：__asm__ 返回类型
    12: "必须返回 str",              # asm.py：编译期求值兜底
}

TOTAL = 15


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    python = sys.executable
    failures = []

    for i in range(1, TOTAL + 1):
        src = os.path.join(HERE, f"test{i}.ecl")
        aot_bin = os.path.join(OUT_DIR, f"aot_{i}.bin")
        run_bin = os.path.join(OUT_DIR, f"run_{i}.bin")
        exe = os.path.join(OUT_DIR, f"test{i}.exe")

        if not os.path.exists(src):
            print(f"[FAIL] test{i}: 找不到 {src}")
            failures.append(i)
            continue

        # 1. 编译（exe 产到 temp，源文件旁边不留产物）
        r = subprocess.run(
            [python, ECL, "compile", src, "--remove-output", "--output", exe],
            capture_output=True, text=True, cwd=HERE)

        want_fail = EXPECT_COMPILE_FAIL.get(i)
        if want_fail is not None:
            out = (r.stdout or "") + (r.stderr or "")
            if r.returncode == 0:
                print(f"[FAIL] test{i}: 本该编译失败，却编译成功了")
                failures.append(i)
            elif want_fail not in out:
                print(f"[FAIL] test{i}: 报错信息里没有 {want_fail!r}")
                print(f"       got: {out.strip()[:200]}")
                failures.append(i)
            else:
                print(f"[PASS] test{i}（预期编译失败）")
            continue

        if r.returncode != 0:
            print(f"[FAIL] compile test{i}: {r.stderr.strip()}")
            failures.append(i)
            continue

        # 2. 跑 exe，输出重定向到 bin
        with open(aot_bin, "wb") as f:
            r = subprocess.run([exe], stdout=f)
        if r.returncode != 0:
            print(f"[FAIL] run exe test{i}: exit={r.returncode}")
            failures.append(i)
            continue

        # 3. 解释器跑同一份源码
        with open(run_bin, "wb") as f:
            r = subprocess.run(
                [python, ECL, "run", src, "--no-cache"],
                stdout=f, cwd=HERE)
        if r.returncode != 0:
            print(f"[FAIL] interpret test{i}: exit={r.returncode}")
            failures.append(i)
            continue

        # 4. 逐行比对（统一换行：解释器走 Python 文本流输出 CRLF，AOT 直接写 LF）
        with open(aot_bin, "rb") as f:
            a = f.read().replace(b"\r\n", b"\n")
        with open(run_bin, "rb") as f:
            b = f.read().replace(b"\r\n", b"\n")
        if a != b:
            print(f"[FAIL] diff test{i}: aot={len(a)}B run={len(b)}B")
            n = min(len(a), len(b))
            for j in range(n):
                if a[j] != b[j]:
                    print(f"       first diff @ {j}: "
                          f"aot={a[max(0, j-20):j+20]!r} "
                          f"run={b[max(0, j-20):j+20]!r}")
                    break
            failures.append(i)
            continue

        print(f"[PASS] test{i}")
    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        sys.exit(1)
    print("ALL PASS")


if __name__ == "__main__":
    main()
