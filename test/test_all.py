# test_all.py —— AOT vs 解释器 输出一致性回归
# 用法：python test_all.py   （在 test 目录下运行，或任意目录均可）
#
# 对 test1.ecl ～ test18.ecl：
#   - 普通用例：compile 出 exe → 跑 exe；再 `ecl.py run` 同一份源码；
#     两份 stdout 必须逐字节相同，且进程都正常退出。
#   - 负例（test11/test12/test17/test18）：它们【故意编译失败】，这里断言
#     编译确实失败，并且报错信息里含约定的文本。
#   - 崩溃用例（CRASH_CASES）：程序必定运行时崩溃，断言 AOT 与解释器的
#     报错里都带「[行 X, 列 Y]」；再断言 --release 构建不带行列号，
#     且 release 构建正常程序的输出与 debug 一致。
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
    11: "expected str, got int",          # 检查器：__asm__ 返回类型
    12: "must return str",                # asm.py：编译期求值兜底
    17: "does not accept the type 'any'",  # 检查器：泛型函数拒绝 any 实参
    18: "does not support type 'str'",    # 检查器：实参类型不在泛型白名单
}

TOTAL = 20

# 未捕获的运行时错误必须带「[行 X, 列 Y]」：AOT 和解释器都要有。
# (名字, 源码, 两端输出里都必须出现的片段)
CRASH_CASES = [
    ("index out of range",
     "x <- [1, 2, 3]\nprint(x[10])\n", "[Line 2, Col 8]"),
    ("index out of range inside function",
     "def boom(x) -> int:\n    y <- x[5]\n    return y\nend\n"
     "print(boom([1, 2]))\n", "[Line 2, Col 11]"),
]


def check_crash_positions(python, failures):
    """跑几个「必定崩溃」的小程序，确认两端的报错都带行列号。"""
    for idx, (name, src, want) in enumerate(CRASH_CASES, 1):
        path = os.path.join(OUT_DIR, f"crash{idx}.ecl")
        exe = os.path.join(OUT_DIR, f"crash{idx}.exe")
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)

        r = subprocess.run(
            [python, ECL, "compile", path, "--remove-output", "--output", exe],
            capture_output=True, text=True, cwd=HERE)
        if r.returncode != 0:
            print(f"[FAIL] crash position {name}: compile failed "
                  f"{(r.stdout + r.stderr).strip()[:160]}")
            failures.append(name)
            continue
        r = subprocess.run([exe], capture_output=True, text=True)
        aot_out = (r.stdout or "") + (r.stderr or "")

        r = subprocess.run([python, ECL, "run", path, "--no-cache"],
                           capture_output=True, text=True, cwd=HERE)
        run_out = (r.stdout or "") + (r.stderr or "")

        ok = True
        for mode, out in (("AOT", aot_out), ("interpreter", run_out)):
            if want not in out:
                print(
                    f"[FAIL] {mode} crash position {name}: missing {want!r} in output")
                print(f"       got: {out.strip()[-200:]}")
                ok = False
        if ok:
            print(f"[PASS] crash position {name} ({want})")
        else:
            failures.append(name)


def check_release_mode(python, failures):
    """--release（仅 AOT）：崩溃报错不带行列号；正常程序输出与 debug 一致。"""
    name, src, _ = CRASH_CASES[0]
    path = os.path.join(OUT_DIR, "crash_release.ecl")
    exe = os.path.join(OUT_DIR, "crash_release.exe")
    with open(path, "w", encoding="utf-8") as f:
        f.write(src)
    r = subprocess.run(
        [python, ECL, "compile", path, "--release", "--remove-output",
         "--output", exe], capture_output=True, text=True, cwd=HERE)
    if r.returncode != 0:
        print(f"[FAIL] release crash case failed to compile: "
              f"{(r.stdout + r.stderr).strip()[:160]}")
        failures.append("release compile")
        return
    r = subprocess.run([exe], capture_output=True, text=True)
    out = ((r.stdout or "") + (r.stderr or "")).strip()
    if "[Line" in out:
        print(f"[FAIL] release build still includes line/column: {out[-160:]}")
        failures.append("release line/column")
    elif "IndexError" not in out or r.returncode == 0:
        print(f"[FAIL] release build dropped error info/exit code: "
              f"rc={r.returncode} {out[-160:]}")
        failures.append("release error info")
    else:
        print(f"[PASS] release crash omits line/column ({out})")

    # 正常程序：release 构建的 stdout 必须和解释器（debug）逐字节一致
    run_bin = os.path.join(OUT_DIR, "run_2.bin")
    if not os.path.exists(run_bin):
        print("[FAIL] release: missing debug output for test2, skipping comparison")
        failures.append("release test2")
        return
    src = os.path.join(HERE, "test2.ecl")
    exe = os.path.join(OUT_DIR, "test2_release.exe")
    r = subprocess.run(
        [python, ECL, "compile", src, "--release", "--remove-output",
         "--output", exe], capture_output=True, text=True, cwd=HERE)
    if r.returncode != 0:
        print(f"[FAIL] release compile of test2 failed: "
              f"{(r.stdout + r.stderr).strip()[:160]}")
        failures.append("release test2")
        return
    rel_bin = os.path.join(OUT_DIR, "test2_release.bin")
    with open(rel_bin, "wb") as f:
        subprocess.run([exe], stdout=f)
    with open(rel_bin, "rb") as f:
        a = f.read().replace(b"\r\n", b"\n")
    with open(run_bin, "rb") as f:
        b = f.read().replace(b"\r\n", b"\n")
    if a != b:
        print(f"[FAIL] release test2 output differs from debug "
              f"(aot={len(a)}B run={len(b)}B)")
        failures.append("release test2 output")
    else:
        print("[PASS] release normal program output matches debug")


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
            print(f"[FAIL] test{i}: cannot find {src}")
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
                print(
                    f"[FAIL] test{i}: expected compile failure, but it succeeded")
                failures.append(i)
            elif want_fail not in out:
                print(
                    f"[FAIL] test{i}: error message does not contain {want_fail!r}")
                print(f"       got: {out.strip()[:200]}")
                failures.append(i)
            else:
                print(f"[PASS] test{i} (expected compile failure)")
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
        if b"ALL TESTS PASSED" not in a:
            print("[FALI] not all pass")
        print(f"[PASS] test{i}")

    check_crash_positions(python, failures)
    check_release_mode(python, failures)
    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        sys.exit(1)
    print("ALL PASS")


if __name__ == "__main__":
    main()
