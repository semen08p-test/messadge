import asyncio
import base64
import json
import struct
import threading
from pathlib import Path
import tkinter as tk
from tkinter import ttk, scrolledtext, filedialog, messagebox

SERVER_HOST = ""  # IP компьютера, где запущен сервер
SERVER_PORT = 8765
MAX_PACKET = 50 * 1024 * 1024


async def send_packet(writer: asyncio.StreamWriter, data: dict) -> None:
    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_PACKET:
        raise ValueError("Сообщение или файл слишком большой")
    writer.write(struct.pack("!I", len(payload)) + payload)
    await writer.drain()


async def read_packet(reader: asyncio.StreamReader) -> dict:
    header = await reader.readexactly(4)
    size = struct.unpack("!I", header)[0]
    if size > MAX_PACKET:
        raise ValueError("Пакет превышает допустимый размер")
    payload = await reader.readexactly(size)
    return json.loads(payload.decode("utf-8"))


class ChatApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Мессенджер")
        self.root.geometry("900x600")
        self.root.minsize(700, 450)

        self.loop: asyncio.AbstractEventLoop | None = None
        self.async_thread: threading.Thread | None = None
        self.reader: asyncio.StreamReader | None = None
        self.writer: asyncio.StreamWriter | None = None
        self.name = ""
        self.connected = False

        self._build_ui()
        self._start_async_loop()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)


    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        # Панель подключения
        conn = ttk.Frame(self.root, padding=8)
        conn.grid(row=0, column=0, sticky="ew")
        conn.columnconfigure(1, weight=1)
        conn.columnconfigure(3, weight=0)
        conn.columnconfigure(5, weight=1)

        ttk.Label(conn, text="Сервер:").grid(row=0, column=0, padx=(0, 4))
        self.host_var = tk.StringVar(value=SERVER_HOST)
        ttk.Entry(conn, textvariable=self.host_var, width=18).grid(row=0, column=1, sticky="ew", padx=(0, 8))

        ttk.Label(conn, text="Порт:").grid(row=0, column=2, padx=(0, 4))
        self.port_var = tk.StringVar(value=str(SERVER_PORT))
        ttk.Entry(conn, textvariable=self.port_var, width=7).grid(row=0, column=3, padx=(0, 8))

        ttk.Label(conn, text="Имя:").grid(row=0, column=4, padx=(0, 4))
        self.name_var = tk.StringVar(value="")
        ttk.Entry(conn, textvariable=self.name_var, width=16).grid(row=0, column=5, sticky="ew", padx=(0, 8))

        self.connect_btn = ttk.Button(conn, text="Подключиться", command=self.connect)
        self.connect_btn.grid(row=0, column=6, padx=(0, 4))
        self.disconnect_btn = ttk.Button(conn, text="Отключиться", command=self.disconnect, state="disabled")
        self.disconnect_btn.grid(row=0, column=7)

        # Основная область
        main = ttk.Panedwindow(self.root, orient="horizontal")
        main.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))

        chat_frame = ttk.Frame(main, padding=(0, 0, 4, 0))
        chat_frame.rowconfigure(1, weight=1)
        chat_frame.columnconfigure(0, weight=1)
        ttk.Label(chat_frame, text="Чат").grid(row=0, column=0, sticky="w")
        self.chat = scrolledtext.ScrolledText(chat_frame, wrap="word", state="disabled", font=("Segoe UI", 10))
        self.chat.grid(row=1, column=0, sticky="nsew")
        self._configure_chat_tags()
        main.add(chat_frame, weight=4)

        users_frame = ttk.Frame(main, padding=(4, 0, 0, 0))
        users_frame.rowconfigure(1, weight=1)
        users_frame.columnconfigure(0, weight=1)
        ttk.Label(users_frame, text="Пользователи").grid(row=0, column=0, sticky="w")
        self.users_list = tk.Listbox(users_frame, exportselection=False, font=("Segoe UI", 10))
        self.users_list.grid(row=1, column=0, sticky="nsew")
        users_scroll = ttk.Scrollbar(users_frame, orient="vertical", command=self.users_list.yview)
        users_scroll.grid(row=1, column=1, sticky="ns")
        self.users_list.config(yscrollcommand=users_scroll.set)
        self.users_list.bind("<Double-Button-1>", self._on_user_double_click)
        ttk.Button(users_frame, text="Обновить", command=self.request_users).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        main.add(users_frame, weight=1)

        # Нижняя панель ввода
        bottom = ttk.Frame(self.root, padding=(8, 0, 8, 8))
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.columnconfigure(2, weight=1)

        ttk.Label(bottom, text="Кому:").grid(row=0, column=0, padx=(0, 4))
        self.recipient_var = tk.StringVar(value="Всем")
        self.recipient_combo = ttk.Combobox(bottom, textvariable=self.recipient_var, values=["Всем"], state="readonly", width=18)
        self.recipient_combo.grid(row=0, column=1, padx=(0, 8))

        self.msg_var = tk.StringVar()
        self.msg_entry = ttk.Entry(bottom, textvariable=self.msg_var)
        self.msg_entry.grid(row=0, column=2, sticky="ew", padx=(0, 8))
        self.msg_entry.bind("<Return>", lambda _e: self.send_message())

        self.send_btn = ttk.Button(bottom, text="Отправить", command=self.send_message)
        self.send_btn.grid(row=0, column=3, padx=(0, 4))
        self.file_btn = ttk.Button(bottom, text="Файл", command=self.send_file)
        self.file_btn.grid(row=0, column=4)

        # Статус
        self.status_var = tk.StringVar(value="Не подключено")
        status = ttk.Label(self.root, textvariable=self.status_var, anchor="w", padding=(8, 2))
        status.grid(row=3, column=0, sticky="ew")

        self._set_connected_state(False)

    def _configure_chat_tags(self) -> None:
        self.chat.tag_configure("system", foreground="#555555")
        self.chat.tag_configure("error", foreground="#b00020")
        self.chat.tag_configure("private", foreground="#0b57d0")
        self.chat.tag_configure("self", foreground="#1b5e20")

    def _set_connected_state(self, connected: bool) -> None:
        self.connected = connected
        state = "normal" if connected else "disabled"
        self.send_btn.config(state=state)
        self.file_btn.config(state=state)
        self.msg_entry.config(state=state)
        self.disconnect_btn.config(state="normal" if connected else "disabled")
        self.connect_btn.config(state="disabled" if connected else "normal")
        self.recipient_combo.config(state="readonly" if connected else "disabled")
        if not connected:
            self.recipient_combo["values"] = ["Всем"]
            self.recipient_var.set("Всем")
            self.users_list.delete(0, "end")


    def _start_async_loop(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.async_thread = threading.Thread(target=self._run_loop, daemon=True)
        self.async_thread.start()

    def _run_loop(self) -> None:
        assert self.loop is not None
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def run_async(self, coro) -> None:
        if self.loop is None:
            return
        asyncio.run_coroutine_threadsafe(coro, self.loop)

    def ui(self, fn, *args) -> None:
        self.root.after(0, fn, *args)


    def append_chat(self, text: str, tag: str | None = None) -> None:
        self.chat.config(state="normal")
        if tag:
            self.chat.insert("end", text + "\n", tag)
        else:
            self.chat.insert("end", text + "\n")
        self.chat.see("end")
        self.chat.config(state="disabled")

    def set_status(self, text: str) -> None:
        self.status_var.set(text)

    def update_users(self, names: list[str]) -> None:
        self.users_list.delete(0, "end")
        values = ["Всем"]
        for user in names:
            self.users_list.insert("end", user)
            if user != self.name:
                values.append(user)
        current = self.recipient_var.get()
        self.recipient_combo["values"] = values
        if current not in values:
            self.recipient_var.set("Всем")

    def _on_user_double_click(self, _event=None) -> None:
        sel = self.users_list.curselection()
        if not sel:
            return
        user = self.users_list.get(sel[0])
        if user and user != self.name:
            self.recipient_var.set(user)


    def connect(self) -> None:
        if self.connected:
            return
        host = self.host_var.get().strip()
        port_text = self.port_var.get().strip()
        name = self.name_var.get().strip() or "anonim"
        if not host:
            messagebox.showerror("Ошибка", "Укажите адрес сервера.")
            return
        try:
            port = int(port_text)
            if not (1 <= port <= 65535):
                raise ValueError
        except ValueError:
            messagebox.showerror("Ошибка", "Порт должен быть числом от 1 до 65535.")
            return
        self.name = name
        self.set_status(f"Подключение к {host}:{port}...")
        self.connect_btn.config(state="disabled")
        self.run_async(self._connect(host, port, name))

    async def _connect(self, host: str, port: int, name: str) -> None:
        try:
            reader, writer = await asyncio.open_connection(host, port)
            await send_packet(writer, {"type": "join", "name": name})
        except Exception as error:
            self.ui(self._on_connect_failed, str(error))
            return
        self.reader = reader
        self.writer = writer
        self.ui(self._on_connected, host, port, name)
        asyncio.create_task(self._receive_loop())

    def _on_connect_failed(self, error: str) -> None:
        self.set_status("Не подключено")
        self.connect_btn.config(state="normal")
        self.append_chat(f"Не удалось подключиться: {error}", "error")
        messagebox.showerror("Ошибка подключения", error)

    def _on_connected(self, host: str, port: int, name: str) -> None:
        self._set_connected_state(True)
        self.set_status(f"Подключено: {name}@{host}:{port}")
        self.append_chat(f"Подключено к {host}:{port} как {name}", "system")
        self.msg_entry.focus_set()
        self.run_async(self._send({"type": "users"}))

    def disconnect(self) -> None:
        if not self.connected and self.writer is None:
            return
        self.run_async(self._disconnect())

    async def _disconnect(self) -> None:
        writer = self.writer
        self.writer = None
        self.reader = None
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
        self.ui(self._on_disconnected, "Отключено пользователем")

    def _on_disconnected(self, reason: str) -> None:
        if not self.connected and self.status_var.get() == reason:
            return
        was_connected = self.connected
        self._set_connected_state(False)
        self.set_status(reason)
        if was_connected or reason != "Отключено пользователем":
            self.append_chat(f"[Система] {reason}", "system")


    async def _send(self, data: dict) -> None:
        writer = self.writer
        if writer is None:
            self.ui(self.append_chat, "Нет соединения с сервером.", "error")
            return
        try:
            await send_packet(writer, data)
        except Exception as error:
            self.ui(self.append_chat, f"Ошибка отправки: {error}", "error")
            self.ui(self._on_disconnected, "Соединение потеряно")

    def send_message(self) -> None:
        if not self.connected:
            return
        text = self.msg_var.get().strip()
        if not text:
            return
        recipient = self.recipient_var.get().strip()
        self.msg_var.set("")
        if recipient and recipient != "Всем":
            self.run_async(self._send({"type": "priv", "recipient": recipient, "text": text}))
        else:
            self.run_async(self._send({"type": "message", "sender": self.name, "text": text}))

    def send_file(self) -> None:
        if not self.connected:
            return
        path_str = filedialog.askopenfilename(title="Выберите файл для отправки")
        if not path_str:
            return
        path = Path(path_str)
        if not path.is_file():
            messagebox.showerror("Ошибка", "Файл не найден.")
            return
        recipient = self.recipient_var.get().strip()
        self.run_async(self._send_file(path, recipient))

    async def _send_file(self, path: Path, recipient: str) -> None:
        try:
            raw = await asyncio.to_thread(path.read_bytes)
            content = base64.b64encode(raw).decode("ascii")
            packet: dict = {
                "type": "file",
                "sender": self.name,
                "name": path.name,
                "content": content,
            }
            if recipient and recipient != "Всем":
                packet["recipient"] = recipient
                self.ui(self.append_chat, f"Отправка файла {path.name} -> {recipient}...", "system")
            else:
                self.ui(self.append_chat, f"Отправка файла {path.name} всем...", "system")
            await self._send(packet)
        except Exception as error:
            self.ui(self.append_chat, f"Не удалось отправить файл: {error}", "error")

    def request_users(self) -> None:
        if not self.connected:
            return
        self.run_async(self._send({"type": "users"}))

    async def _receive_loop(self) -> None:
        try:
            while self.reader is not None:
                data = await read_packet(self.reader)
                self._handle_packet(data)
        except asyncio.IncompleteReadError:
            self.ui(self._on_disconnected, "Сервер закрыл соединение")
        except asyncio.CancelledError:
            return
        except Exception as error:
            self.ui(self._on_disconnected, f"Соединение потеряно: {error}")

    def _handle_packet(self, data: dict) -> None:
        kind = data.get("type")
        if kind == "priv":
            sender = data.get("sender", "?")
            text = data.get("text", "")
            self.ui(self.append_chat, f"[Личное от {sender}]: {text}", "private")
        elif kind == "priv_sent":
            recipient = data.get("recipient", "?")
            text = data.get("text", "")
            self.ui(self.append_chat, f"[Личное для {recipient}]: {text}", "self")
        elif kind == "message":
            sender = data.get("sender", "?")
            text = data.get("text", "")
            tag = "self" if sender == self.name else None
            self.ui(self.append_chat, f"{sender}: {text}", tag)
        elif kind == "file":
            self._handle_file_packet(data)
        elif kind == "error":
            self.ui(self.append_chat, f"Ошибка: {data.get('text', 'неизвестная ошибка')}", "error")
        elif kind == "system":
            self.ui(self.append_chat, f"[Система] {data.get('text', '')}", "system")
            self.run_async(self._send({"type": "users"}))
        elif kind == "users":
            names = data.get("names", [])
            if isinstance(names, list):
                self.ui(self.update_users, [str(n) for n in names])

    def _handle_file_packet(self, data: dict) -> None:
        try:
            name = Path(str(data.get("name", "file"))).name
            content = base64.b64decode(data.get("content", ""), validate=True)
            folder = Path("received_files")
            folder.mkdir(exist_ok=True)
            path = folder / name
            # избегаем перезаписи существующего файла
            if path.exists():
                stem, suffix = path.stem, path.suffix
                i = 1
                while path.exists():
                    path = folder / f"{stem}_{i}{suffix}"
                    i += 1
            path.write_bytes(content)
            sender = data.get("sender", "?")
            recipient = str(data.get("recipient", "")).strip()
            if recipient:
                self.ui(self.append_chat, f"{sender} отправил вам файл: {path}", "private")
            else:
                self.ui(self.append_chat, f"{sender} отправил файл: {path}", "system")
        except Exception as error:
            self.ui(self.append_chat, f"Ошибка получения файла: {error}", "error")

    def on_close(self) -> None:
        if self.writer is not None and self.loop is not None:
            try:
                fut = asyncio.run_coroutine_threadsafe(self._disconnect(), self.loop)
                fut.result(timeout=2)
            except Exception:
                pass
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self.loop.stop)
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    # немного улучшаем вид ttk на Windows
    try:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        elif "clam" in style.theme_names():
            style.theme_use("clam")
    except Exception:
        pass
    ChatApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
