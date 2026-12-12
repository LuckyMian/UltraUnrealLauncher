"""Private SSH transport for the ERP DEV loopback endpoint."""
import asyncio
import contextlib
import re
import socket
import subprocess

CHANNEL = 'figgo_erp_dev'
ADDRESS = 'ssh+ws://172.16.1.84:22222/uul'
HOST = 'devops@172.16.1.84'
SSH = ('ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
       '-o', 'ConnectTimeout=6', '-o', 'ServerAliveInterval=20', '-p', '22222')


@contextlib.asynccontextmanager
async def _ssh(*args):
    proc = await asyncio.create_subprocess_exec(
        *SSH, *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        yield proc
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        await proc.wait()


@contextlib.asynccontextmanager
async def open_erp():
    async with _ssh(HOST, r'Get-Content C:\ERP\deploy\dev\uul\token') as auth:
        raw, _ = await asyncio.wait_for(auth.communicate(b''), 10)
        if auth.returncode or not re.fullmatch(rb'[0-9a-f]{64}', raw.strip()):
            raise ConnectionError('无法读取 ERP DEV 凭据，请检查 84 号机 SSH 密钥与主机信任')

    async with _ssh('-W', '127.0.0.1:8765', HOST) as proc:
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
