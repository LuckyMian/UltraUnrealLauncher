"""ERP 双环境共用受管 SSH 连接。"""
import asyncio
import contextlib
import re
import socket
import subprocess
from pathlib import Path

CHANNEL = 'figgo_erp_dev'
PROD = 'figgo_erp_prod'
TARGETS = {CHANNEL: ('dev', '127.0.0.1:8765'), PROD: ('prod', '127.0.0.1:8766')}
ADDRESS = 'ssh+ws://172.16.1.84:22222/uul'
HOST = 'devops@172.16.1.84'
HOST_KEYS = Path(__file__).resolve().with_name('erp_known_hosts')
SSH = ('ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
       '-o', f'UserKnownHostsFile="{HOST_KEYS.as_posix()}"', '-o', 'GlobalKnownHostsFile=none',
       '-o', 'UpdateHostKeys=no', '-o', 'HostKeyAlgorithms=ssh-ed25519',
       '-o', 'ConnectTimeout=6', '-o', 'ServerAliveInterval=20', '-p', '22222')


@contextlib.asynccontextmanager
async def _ssh(*args, capture_error=False):
    try:
        proc = await asyncio.create_subprocess_exec(
            *SSH, *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE if capture_error else asyncio.subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except FileNotFoundError:
        raise ConnectionError('未找到 ssh，请安装 OpenSSH 客户端并检查 PATH') from None
    try:
        yield proc
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        await proc.wait()


@contextlib.asynccontextmanager
async def open_erp(channel=CHANNEL):
    env, target = TARGETS[channel]
    label = 'ERP DEV' if channel == CHANNEL else 'ERP 正式'
    async with _ssh(HOST, rf'Get-Content C:\ERP\deploy\{env}\uul\token', capture_error=True) as auth:
        try:
            raw, err = await asyncio.wait_for(auth.communicate(b''), 10)
        except TimeoutError:
            raise ConnectionError(f'读取 {label} 凭据超时，请检查内网连接') from None
        if auth.returncode == 255:
            if b'permission denied' in err.lower():
                raise ConnectionError(f'{label} SSH 登录失败，请检查当前用户密钥及 84 号机公钥授权')
            if b'host key' in err.lower():
                raise ConnectionError(f'{label} 主机公钥校验失败，请联系管理员核对服务器身份')
            raise ConnectionError(f'{label} SSH 连接失败，请检查内网、172.16.1.84:22222 和 SSH 配置')
        if auth.returncode or not re.fullmatch(rb'[0-9a-f]{64}', raw.strip()):
            raise ConnectionError(f'SSH 已登录，但 {label} 凭据不可读或格式错误，请联系服务管理员')

    async with _ssh('-W', target, HOST) as proc:
        # A private pair avoids exposing a local TCP listener or racing for ports.
        client, peer = socket.socketpair()
        client.setblocking(False)
        reader, writer = await asyncio.open_connection(sock=peer)

        async def pump(src, dst):
            try:
                while data := await src.read(65536):
                    dst.write(data)
                    await dst.drain()
            finally:
                dst.close()

        tasks = [asyncio.create_task(pump(reader, proc.stdin)), asyncio.create_task(pump(proc.stdout, writer))]
        try:
            yield client, raw.strip().decode('ascii')
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            client.close()
