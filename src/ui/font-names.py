import tkinter as tk
import tkinter.font as tkfont

root = tk.Tk()
root.withdraw() # Hide the window

fonts = sorted(list(set(f for f in tkfont.families(root))))

print(f"Total fonts found: {len(fonts)}\n")
for font in fonts:
    print(font)
    
root.destroy()