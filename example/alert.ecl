from messagebox import alert, warn, error, ask, pick_file, save_file, pick_file_filter

print("---- GUI 手动测试 ----")

alert("信息弹窗")
warn("警告弹窗")
error("错误弹窗")

r <- ask("要继续测试吗？")
print("ask 返回:", 7-r)
if r != 6:
    exit(0)
end

path <- pick_file()
print("打开:", path if path != none else "(取消)")

img <- pick_file_filter("图片|*.png;*.jpg|所有文件|*.*", "选择图片")
print("图片:", img if img != none else "(取消)")

sp <- save_file()
print("保存到:", sp if sp != none else "(取消)")

print("---- 测试完毕 ----")
