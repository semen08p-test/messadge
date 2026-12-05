import asyncio
import json
import struct

HOST = "0.0.0.0"
PORT = 8765
MAX_PACKET = 50*1024*1024  # 50 МБ максимальный размер файла или сообщения

clients: dict[asyncio.StreamWriter, str] = {}

async def send_packet(writer: asyncio.StreamWriter, data: dict) -> None:
    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_PACKET:
        raise ValueError("Сообщение слишком большое")
    writer.write(struct.pack("!I", len(payload)) + payload)
    await writer.drain()

async def read_packet(reader: asyncio.StreamReader) -> dict:
    header = await reader.readexactly(4)
    size = struct.unpack("!I", header)[0]
    if size > MAX_PACKET:
        raise ValueError("Пакет превышает допустимый размер")
    payload = await reader.readexactly(size)
    data = json.loads(payload.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Ожидался JSON-объект")
    return data

async def broadcast(data: dict) -> None:
    failed = []
    for writer in list(clients):
        try:
            await send_packet(writer, data)
        except (ConnectionError, OSError, ValueError):
            failed.append(writer)
    for writer in failed:
        clients.pop(writer, None)
        writer.close()

async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    peer = writer.get_extra_info("peername")
    try:
        name_data = await read_packet(reader)
        if name_data.get("type") != "join":
            return
        name = str(name_data.get("name", "anonim")).strip()[:32] or "anonim"
        clients[writer] = name
        print(f"Подключился клиент: {name} ({peer})")
        await broadcast({"type": "system", "text": f"{name} connect"})
        while True:
            data = await read_packet(reader)
            if data.get("type") == "priv":
                recipient = str(data.get("recipient", "")).strip()
                text = str(data.get("text", "")).strip()
                target = next((writer for writer, client_name in clients.items() 
                               if client_name.lower() == recipient.lower()), None) 
                if target is None: 
                    await send_packet(writer, {"type": "error", "text": f"Пользователь {recipient} не найден"}) 
                    continue
                await send_packet(target, {"type": "priv",     "sender":    name,     "text": text})
                await send_packet(writer, {"type": "priv_sent","recipient": recipient,"text": text})
            elif data.get("type") == "users":
                names = sorted(set(clients.values()), key=str.lower)
                await send_packet(writer, {"type": "users", "names": names})
            elif data.get("type") == "message":
                text = str(data.get("text", "")).strip()
                if text:
                    await broadcast({"type": "message", "sender": name, "text": text[:5000]})
            elif data.get("type") == "file":
                recipient = str(data.get("recipient", "")).strip()
                filename  = str(data.get("name", "file"))[:255]
                content = data.get("content")
                if not isinstance(content, str):
                    await send_packet(writer, {"type": "error", "text": "Некорректные данные файла"})
                    continue
                packet = {"type": "file", "sender": name, "recipient": recipient, "name": filename, "content": content}
                if recipient:
                    target = next((w for w, client_name in clients.items() 
                                  if client_name.casefold() == recipient.casefold()), None) 
                    if target is None:
                        await send_packet(writer, {"type": "error", "text":"Получатель {recipient} не найден"})
                        continue
                    await send_packet(target, packet)
                else:
                    await broadcast(packet)
    except (asyncio.IncompleteReadError, ConnectionError, OSError, ValueError,
            UnicodeDecodeError, json.JSONDecodeError):
        pass
    finally:
        clients.pop(writer, None)
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass
        print(f"Отключился клиент: {name if 'name' in locals() else peer}")

async def main() -> None:
    server = await asyncio.start_server(handle_client, HOST, PORT)
    print(f"Сервер запущен адрес:порт {HOST}:{PORT}")
    async with server:
        await server.serve_forever()

if __name__ == "__main__":
    asyncio.run(main())
