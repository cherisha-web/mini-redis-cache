import socket

def send_command(*args):
    msg = f"*{len(args)}\r\n"
    for a in args:
        msg += f"${len(a)}\r\n{a}\r\n"
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.connect(("localhost", 5000))
    s.sendall(msg.encode())
    print(s.recv(1024).decode())
    s.close()

send_command("SET", "greeting", "hello world")
send_command("GET", "greeting")