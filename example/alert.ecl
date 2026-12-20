from messagebox import alert, warn, error, ask, pick_file, save_file, pick_file_filter

print("---- GUI manual test ----")

alert("Information dialog")
warn("Warning dialog")
error("Error dialog")

r <- ask("Continue testing?")
print("ask returned:", 7-r)
if r != 6:
    exit(0)
end

path <- pick_file()
print("Opened:", path if path != none else "(canceled)")

img <- pick_file_filter("Images|*.png;*.jpg|All Files|*.*", "Select Image")
print("Image:", img if img != none else "(canceled)")

sp <- save_file()
print("Saved to:", sp if sp != none else "(canceled)")

print("---- Test finished ----")
