pass_count <- 0
fail_count <- 0
def check(name, cond):
    if cond:
        global.pass_count <- pass_count + 1
        print("[PASS]", name)
    else:
        global.fail_count <- fail_count + 1
        eprint("[FAIL]", name)
    end
end

def finish():
    # ---------- 汇总 ----------
    print("========================================")
    print("Passed:", pass_count, "Failed:", fail_count)
    if fail_count == 0:
        print("ALL TESTS PASSED")
    else:
        eprint("SOME TESTS FAILED")
    end
end
