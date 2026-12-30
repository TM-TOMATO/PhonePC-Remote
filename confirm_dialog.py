"""
PhonePC Remote - Confirmation Dialog
Displays a modern, top-most confirmation window for saving trusted devices.
The desktop app shows it as its own window. The terminal version runs this file:
exits with code 0 on [예(승인)], code 1 on [아니오(거부)] or timeout.
"""

import sys
import tkinter as tk

AUTO_REJECT_MS = 60000
# A click that was already on its way when the window opened must not approve anything
APPROVE_AFTER_MS = 700


def fill_dialog(window, device_name, on_choice):
    """Build the question inside a Tk or Toplevel window. on_choice gets True or False."""
    window.title("PhonePC Remote - 본인 확인")
    window.resizable(False, False)
    window.configure(bg="#0b0f19")
    window.attributes("-topmost", True)

    # Header
    hdr = tk.Frame(window, bg="#111827", padx=18, pady=12)
    hdr.pack(fill=tk.X)
    tk.Label(hdr, text="📱 본인 확인 (컴퓨터 저장 승인)", font=("Malgun Gothic", 12, "bold"), fg="#38bdf8", bg="#111827").pack(anchor="w")

    # Buttons: packed before the text, so they keep their space on scaled displays.
    # No keyboard focus: a key that is still on its way must not press them.
    btn_box = tk.Frame(window, bg="#111827", padx=16, pady=12)
    btn_box.pack(fill=tk.X, side=tk.BOTTOM)

    yes_btn = tk.Button(
        btn_box, text="✔ 예 (등록 승인)", font=("Malgun Gothic", 10, "bold"),
        bg="#0284c7", fg="#ffffff", activebackground="#0369a1", activeforeground="#ffffff",
        disabledforeground="#7dd3fc", state=tk.DISABLED,
        bd=0, padx=16, pady=8, cursor="hand2", takefocus=0, command=lambda: on_choice(True)
    )
    yes_btn.pack(side=tk.RIGHT, padx=(8, 0))
    tk.Button(
        btn_box, text="✖ 아니오 (거부)", font=("Malgun Gothic", 10),
        bg="#334155", fg="#e2e8f0", activebackground="#475569", activeforeground="#ffffff",
        bd=0, padx=14, pady=8, cursor="hand2", takefocus=0, command=lambda: on_choice(False)
    ).pack(side=tk.RIGHT)

    # Body
    body = tk.Frame(window, bg="#0b0f19", padx=20, pady=16)
    body.pack(fill=tk.BOTH, expand=True)

    msg1 = f"스마트폰 [{device_name}]에서\n이 PC를 '저장된 컴퓨터'로 등록 요청했습니다."
    tk.Label(body, text=msg1, font=("Malgun Gothic", 11, "bold"), fg="#ffffff", bg="#0b0f19", justify="left").pack(anchor="w", pady=(0, 10))

    msg2 = (
        "승인하시면 다음 접속부터 비밀번호(PIN)나 QR 코드 없이\n"
        "원클릭으로 즉시 연결하여 원격 제어할 수 있습니다.\n\n"
        "본인이 직접 요청하신 것이 맞습니까?\n"
        "(이 창은 PC에서만 누를 수 있습니다.)"
    )
    tk.Label(body, text=msg2, font=("Malgun Gothic", 9), fg="#94a3b8", bg="#0b0f19", justify="left").pack(anchor="w")

    window.protocol("WM_DELETE_WINDOW", lambda: on_choice(False))
    timers = [
        window.after(AUTO_REJECT_MS, lambda: on_choice(False)),
        window.after(APPROVE_AFTER_MS, lambda: yes_btn.configure(state=tk.NORMAL)),
    ]

    def cancel_timers(event):
        if event.widget is window:
            for timer in timers:
                window.after_cancel(timer)

    window.bind("<Destroy>", cancel_timers)

    # Size from the content: fonts grow with the display scaling, a fixed size does not
    window.update_idletasks()
    width = max(460, window.winfo_reqwidth())
    height = window.winfo_reqheight()
    x = (window.winfo_screenwidth() - width) // 2
    y = (window.winfo_screenheight() - height) // 2
    window.geometry(f"{width}x{height}+{x}+{y}")

    window.bell()
    window.lift()
    window.focus_force()


def main():
    root = tk.Tk()
    choice = []

    def on_choice(accepted):
        choice.append(accepted)
        root.destroy()

    fill_dialog(root, sys.argv[1] if len(sys.argv) > 1 else "스마트폰", on_choice)
    root.mainloop()
    sys.exit(0 if choice == [True] else 1)


if __name__ == "__main__":
    main()
