"""Bounded WebSocket/JSON-RPC over Codex's existing local Unix socket.

The shared server is never started, updated or signalled. While none is running,
saved-thread checks use a private stdio server. No remote listener or dependency.
"""
from .diagnostics import timed, event

from contextlib import contextmanager
import base64
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import time
import uuid
from .model import ParkingError, Uncertain, NotSubmitted


class LocalWebSocket:
    def __init__(self, path):
        self.connection=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            self.connection.settimeout(30)
            self.connection.connect(str(path));self.buffer=b''
            key=base64.b64encode(os.urandom(16)).decode()
            self.connection.sendall(('GET / HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: '+key+'\r\n\r\n').encode())
            while b'\r\n\r\n' not in self.buffer:
                data=self.connection.recv(4096)
                if not data:
                    raise ParkingError('Codex closed the handshake.')
                self.buffer+=data
                if len(self.buffer)>16384:raise ParkingError('Oversized Codex handshake.')
            headers,self.buffer=self.buffer.split(b'\r\n\r\n',1)
            lines=headers.decode().split('\r\n')
            values={k.lower():v.strip() for k,v in (line.split(':',1) for line in lines[1:])}
            accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            if (lines[0].split()[1]!='101' or values.get('sec-websocket-accept')!=accept
                    or values.get('upgrade', '').lower() != 'websocket'
                    or 'upgrade' not in [v.strip().lower() for v in values.get('connection', '').split(',')]):
                raise ParkingError('Codex rejected the local WebSocket handshake.')
        except Exception:
            self.connection.close()
            raise

    def close(self):self.connection.close()

    def take(self,size):
        while len(self.buffer)<size:
            data=self.connection.recv(min(65536,size-len(self.buffer)))
            if not data:raise Uncertain('Codex closed the local connection.')
            self.buffer+=data
        result,self.buffer=self.buffer[:size],self.buffer[size:]
        return result

    def send(self,value,opcode=1):
        body=json.dumps(value).encode() if opcode==1 else value
        mask=os.urandom(4);size=len(body)
        prefix=bytes([0x80|opcode])
        prefix+=bytes([0x80|size]) if size<126 else (bytes([0xfe])+struct.pack('!H',size) if size<65536 else bytes([0xff])+struct.pack('!Q',size))
        self.connection.sendall(prefix+mask+bytes(b^mask[i%4] for i,b in enumerate(body)))

    def receive(self):
        message=b''; fragmented=False
        while True:
            a,b=self.take(2);opcode=a&15;size=b&127
            if a&0x70 or b&0x80:raise ParkingError('Unsupported Codex WebSocket frame.')
            if opcode>=8 and (not a&0x80 or size>125):
                raise ParkingError('Invalid Codex WebSocket control frame.')
            if size==126:size=struct.unpack('!H',self.take(2))[0]
            elif size==127:size=struct.unpack('!Q',self.take(8))[0]
            if size+len(message)>8*1024*1024:raise ParkingError('Codex response exceeded the size limit.')
            payload=self.take(size)
            if opcode==8:raise Uncertain('Codex closed its local connection.')
            if opcode==9:self.send(payload,opcode=10);continue
            if opcode==10:continue
            if opcode not in (0,1):raise ParkingError('Unexpected Codex WebSocket message.')
            if (opcode==0 and not fragmented) or (opcode==1 and fragmented):
                raise ParkingError('Invalid Codex WebSocket fragment order.')
            fragmented=True
            message+=payload
            if a&0x80:return json.loads(message)


# All a reopen needs before its first Codex tab exists. Identifying live tabs is
# deliberately absent: only the shared server knows which tab holds which thread.
PRIVATE_METHODS=('thread/read','thread/turns/list','thread/unarchive')


class PrivateServer:
    """Codex's app server on stdio, for this process alone.

    After a restart no shared server is running, yet a reopen must verify and
    unarchive saved threads before any Codex tab exists. Starting the shared
    server here makes the first Codex tab stop and ask to restart it with its own
    settings, so that start is left to Codex itself.
    """
    def __init__(self, argv):
        self.process=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        self.connection=self;self.timeout=30;self.buffer=b''

    def settimeout(self,seconds):self.timeout=seconds

    def alive(self):return self.process.poll() is None

    def send(self,value,opcode=1):
        self.process.stdin.write(json.dumps(value).encode()+b'\n');self.process.stdin.flush()

    def receive(self):
        deadline=time.monotonic()+self.timeout
        while b'\n' not in self.buffer:
            ready,_,_=select.select([self.process.stdout],[],[],max(0,deadline-time.monotonic()))
            if not ready:raise socket.timeout()
            data=os.read(self.process.stdout.fileno(),65536)
            if not data:raise Uncertain('Codex closed the local connection.')
            self.buffer+=data
            if len(self.buffer)>8*1024*1024:raise ParkingError('Codex response exceeded the size limit.')
        line,self.buffer=self.buffer.split(b'\n',1)
        return json.loads(line)

    def close(self):
        for stream in (self.process.stdin,self.process.stdout):
            try:stream.close()
            except OSError:pass
        try:self.process.wait(5)  # It exits by itself once its input closes.
        except subprocess.TimeoutExpired:
            self.process.kill();self.process.wait()


def private_server_command(executable='codex'):
    # Prefer the build the shared server runs, so both agree on the saved state.
    managed=Path.home()/'.codex/packages/app-server-daemon/current/bin/codex'
    if managed.is_file():return [str(managed),'app-server']
    from .agents import AGENT_PATH
    import shlex
    return ['/bin/zsh','-lc',AGENT_PATH+' && exec '+shlex.quote(executable)+' app-server']


class CodexRPC:
    def __init__(self, executable='codex', socket=None, authorize_interrupt=None):
        self.socket=Path(socket) if socket else Path.home()/'.codex/app-server-control/app-server-control.sock'
        self.authorize_interrupt=authorize_interrupt
        self._session=None
        self._next_id=0
        # Fixture sockets never reach a real Codex.
        self.private_command=None if socket else (lambda:private_server_command(executable))
        self._private=None

    def close_private(self):
        if self._private is not None:
            self._private.close();self._private=None

    def open(self,method):
        """The transport for one call, and whether this call must close it."""
        if self._session is not None:return self._session,False
        if self.socket.is_socket():
            try:
                transport=LocalWebSocket(self.socket)
                self.close_private()
                return transport,True
            except (ConnectionRefusedError,FileNotFoundError):
                # A socket left behind by a server that is gone.
                if self.private_command is None or method not in PRIVATE_METHODS:raise
        if self.private_command is None or method not in PRIVATE_METHODS:
            raise ParkingError('The existing local Codex server is not available.')
        if self._private is not None and not self._private.alive():self.close_private()
        if self._private is None:
            import atexit
            event('codex.private_server')
            self._private=PrivateServer(self.private_command())
            atexit.register(self.close_private)
        return self._private,False

    @contextmanager
    def connected(self):
        if self._session is not None:raise ParkingError('Codex connection is already in use.')
        self._session=LocalWebSocket(self.socket)
        try:yield self
        finally:
            self._session.close();self._session=None

    @timed('codex.rpc')
    def call(self, method, params, mutation=False, authorize=None):
        event("codex.request", method=method, mutation=mutation)
        try:
            transport,owned=self.open(method)
        except Exception as error:
            if mutation: raise NotSubmitted(str(error)) from error
            raise
        submitted=completed=False
        deadline=time.monotonic()+30
        def response(identifier):
            for _ in range(1000):
                remaining=deadline-time.monotonic()
                if remaining<=0:raise Uncertain('Codex request deadline expired.')
                transport.connection.settimeout(remaining)
                packet=transport.receive()
                if packet.get('id')==identifier:
                    if 'error' in packet:raise ParkingError(str(packet['error']))
                    return packet['result']
            raise Uncertain('Too many notifications while waiting for Codex.')
        try:
            if not getattr(transport,'initialized',False):
                self._next_id+=1;identifier=self._next_id
                transport.send(dict(id=identifier,method='initialize',params=dict(clientInfo=dict(name='free_parking',version='0.2.0'),capabilities=dict(experimentalApi=True))))
                response(identifier);transport.send(dict(method='initialized',params={}))
                transport.initialized=True
            if mutation:
                permit=authorize or self.authorize_interrupt
                if permit is None:raise ParkingError('Codex interruption requires an exact owned-session permit.')
                permit(params['threadId'],params.get('turnId'))
            self._next_id+=1;identifier=self._next_id
            # Inventory/authorization has its own bounded wait. It must not
            # consume the reply deadline before the mutation is even sent.
            deadline=time.monotonic()+30
            transport.connection.settimeout(30)
            submitted=True  # A partial send is uncertain too; never replay it automatically.
            transport.send(dict(id=identifier,method=method,params=params))
            result=response(identifier);completed=True
            return result
        except Exception as error:
            if mutation and not submitted: raise NotSubmitted(str(error)) from error
            if isinstance(error, (TimeoutError,socket.timeout)):
                raise Uncertain('Codex request timed out; no automatic replay.') from error
            raise
        finally:
            if owned:transport.close()
            elif transport is self._private and not completed:self.close_private()  # Never reuse a half-read reply.

    @timed('codex.read')
    def read(self,sid):
        uuid.UUID(sid)
        thread=self.call('thread/read',dict(threadId=sid,includeTurns=False))['thread']
        try:
            turns=self.call('thread/turns/list',dict(threadId=sid,limit=1,sortDirection='desc',itemsView='notLoaded'))
        except ParkingError as error:
            if 'not materialized yet' in str(error):
                raise ParkingError('This new Codex tab has no saved conversation yet. Send its first message before parking.') from error
            raise
        thread['turns']=turns['data']
        return thread

    def interrupt(self,sid,turn,authorize=None):
        uuid.UUID(sid)
        return self.call('turn/interrupt',dict(threadId=sid,turnId=turn),mutation=True,authorize=authorize)
