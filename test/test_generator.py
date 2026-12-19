# test_generator.py —— 生成器 / 迭代协议回归（解释器 + AOT）
# 用法：python test/test_generator.py
#
#   1. test20.ecl：解释器跑一遍、AOT 编译成 exe 跑一遍，输出逐字节一致，
#      且都输出 ALL TESTS PASSED
#   2. 若干负例：静态检查 / 编译期给出约定报错

import os
import subprocess
import sys

ECL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ecl.py")
HERE = os.path.dirname(os.path.abspath(__file__))
TEMP = os.path.join(HERE, "temp")

# (名字, 源码, 输出里必须出现的文本)
NEGATIVE_CASES = [
    ("顶层 yield",
     "yield 1\n",
     "yield 只能在函数体里使用"),
    ("类体 yield",
     "class A:\n    yield 1\nend\n",
     "yield 只能在函数体里使用"),
    ("生成器注解成别的返回类型",
     "def f() -> int:\n    yield 1\nend\n",
     "返回类型是 generator"),
    ("生成器里 return 带值",
     "def f():\n    yield 1\n    return 2\nend\n",
     "生成器里的 return 不能带值"),
    ("泛型函数里的 yield",
     "def T[int] f(T x):\n    yield x\nend\n",
     "暂不支持 yield"),
]


def main():
    os.makedirs(TEMP, exist_ok=True)
    python = sys.executable
    failures = []

    # 1. 解释器跑 test20.ecl
    src = os.path.join(HERE, "test20.ecl")
    r = subprocess.run(
        [python, ECL, "run", src, "--no-cache"],
        capture_output=True, text=True, cwd=HERE)
    run_out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0 or "[FAIL]" in run_out \
            or "ALL TESTS PASSED" not in run_out:
        print("[FAIL] test20（解释器：生成器/迭代协议）")
        print("       " + run_out.strip()[-400:].replace("\n", "\n       "))
        failures.append("test20 解释器")
    else:
        print("[PASS] test20（解释器：生成器/迭代协议）")

    # 2. AOT 编译并运行 test20.ecl，和解释器输出逐字节比较
    exe = os.path.join(TEMP, "test20.exe")
    r = subprocess.run(
        [python, ECL, "compile", src, "--remove-output",
         "--output", exe],
        capture_output=True, text=True, cwd=HERE)
    compile_out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        print("[FAIL] test20（AOT 编译失败）")
        print("       " + compile_out.strip()
              [-400:].replace("\n", "\n       "))
        failures.append("test20 AOT 编译")
    else:
        r = subprocess.run([exe], capture_output=True, text=True, cwd=HERE)
        aot_out = (r.stdout or "") + (r.stderr or "")
        if r.returncode != 0 or "[FAIL]" in aot_out \
                or "ALL TESTS PASSED" not in aot_out:
            print("[FAIL] test20（AOT：生成器/迭代协议）")
            print("       " + aot_out.strip()
                  [-400:].replace("\n", "\n       "))
            failures.append("test20 AOT")
        elif aot_out.replace("\r\n", "\n") != run_out.replace("\r\n", "\n"):
            print("[FAIL] test20：AOT 与解释器输出不一致")
            failures.append("test20 一致性")
        else:
            print("[PASS] test20（AOT，与解释器逐字节一致）")

    # 3. 负例：静态检查 / 编译错误
    for idx, (name, code, want) in enumerate(NEGATIVE_CASES, 1):
        path = os.path.join(TEMP, f"gen_neg_{idx}.ecl")
        with open(path, "w", encoding="utf-8") as f:
            f.write(code)
        r = subprocess.run(
            [python, ECL, "run", path, "--no-cache"],
            capture_output=True, text=True, cwd=HERE)
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode == 0:
            print(f"[FAIL] 负例 {name}: 本该失败却成功了")
            failures.append(name)
        elif want not in out:
            print(f"[FAIL] 负例 {name}: 输出里没有 {want!r}")
            print(f"       got: {out.strip()[-200:]}")
            failures.append(name)
        else:
            print(f"[PASS] 负例 {name}")

    print()
    if failures:
        print(f"{len(failures)} FAILED: {failures}")
        sys.exit(1)
    print("ALL PASS")


if __name__ == "__main__":
    main()
