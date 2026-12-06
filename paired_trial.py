"""Loopback fixture for PAIRED_REVIEW.md and the original workshop workflow."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from http.client import HTTPConnection, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread

from app.intake.http import WorkshopServer
from demo import QuietHandler, WorkshopClient, _expect as expect, _publish, running_workshop

DESKS = ('L', 'R')


@dataclass
class Pause:
    after_reply: bool
    drop_success: bool
    entered: Event = field(default_factory=Event)
    release: Event = field(default_factory=Event)

    def reach(self):
        self.entered.set()
        if not self.release.wait(12):
            raise TimeoutError('fixture did not release the HTTP exchange')

    def wait(self):
        if not self.entered.wait(5):
            raise AssertionError('no exchange reached the controlled HTTP relay')


class RelayHandler(BaseHTTPRequestHandler):
    def log_request(self, code='-', size='-'):
        pass

    def forward(self):
        with self.server.gate_lock:
            gate = self.server.next_gate
            self.server.next_gate = None
        if gate is not None and not gate.after_reply:
            gate.reach()
        if self.server.offline.is_set() or self.server.target is None:
            self.reply(503, 'application/json', b'{"error":"relay_unavailable"}')
            return
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length) if length else None
        skip = {'connection', 'content-length', 'transfer-encoding', 'host'}
        headers = {key: value for key, value in self.headers.items() if key.lower() not in skip}
        with closing(HTTPConnection(*self.server.target, timeout=10)) as peer:
            peer.request(self.command, self.path, body, headers)
            with closing(peer.getresponse()) as answer:
                status = answer.status
                content_type = answer.getheader('Content-Type', 'application/json')
                payload = answer.read()
        if gate is not None and gate.after_reply:
            gate.reach()
            if gate.drop_success and 200 <= status < 300:
                self.close_connection = True
                return
        self.reply(status, content_type, payload)

    def reply(self, status, content_type, payload):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = forward


class Relay(ThreadingHTTPServer):
    def __init__(self):
        self.target = None
        self.offline = Event()
        self.gate_lock = Lock()
        self.next_gate = None
        super().__init__(('127.0.0.1', 0), RelayHandler)

    @property
    def url(self):
        host, port = self.server_address
        return f'http://{host}:{port}'

    @contextmanager
    def intercept(self, *, after_reply=False, drop_success=False):
        pause = Pause(after_reply, drop_success)
        with self.gate_lock:
            if self.next_gate is not None:
                raise RuntimeError('an exchange is already armed on the relay')
            self.next_gate = pause
        try:
            yield pause
        finally:
            pause.release.set()
            with self.gate_lock:
                if self.next_gate is pause:
                    self.next_gate = None


@contextmanager
def serving(server):
    with server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class Trial:
    def __init__(self, root, label):
        data = json.loads((Path(__file__).parent / 'examples' / 'workday.json').read_text(encoding='utf-8'))
        self.diagram = data['diagram_id']
        self.shift = data['shift']['shift_id']
        self.signed_at = data['signed_at']
        self.rect = data['single_selection']
        self.paths = {desk: root / f'{label}-{desk}.sqlite3' for desk in DESKS}
        self.pages = {}
        for desk, path in self.paths.items():
            with running_workshop(path, self.clock) as server:
                client = WorkshopClient(server)
                client.send('POST', '/shifts', data['shift'])
                if desk == 'R':
                    _publish(client, 'another-map', data['first_pages'], data['first_changes'])
                edition = _publish(client, self.diagram, data['first_pages'], data['first_changes'])
                self.pages[desk] = edition['pages'][0]['page_id']

    def clock(self):
        return self.signed_at

    @contextmanager
    def running(self, *, pilot=False):
        with ExitStack() as stack:
            relays = {desk: stack.enter_context(serving(Relay())) for desk in DESKS}
            clients = {}
            for desk, other in (('L', 'R'), ('R', 'L')):
                server = WorkshopServer(('127.0.0.1', 0), self.paths[desk], clock=self.clock, handler=QuietHandler)
                if pilot:
                    server.paired_trial = {
                        'desk': desk, 'peer_url': relays[other].url, 'shift_id': self.shift,
                        'diagram_id': self.diagram, 'page_id': self.pages[desk],
                    }
                stack.enter_context(serving(server))
                relays[desk].target = server.server_address
                clients[desk] = WorkshopClient(server)
            yield clients, relays

    def sign(self, client, desk, request_id):
        receipt = client.send('POST', '/comments', {
            'request_id': request_id, 'diagram_id': self.diagram,
            'page_id': self.pages[desk], 'rect': self.rect,
        }, expected=201)['receipt']
        item, = client.send('GET', f'/reviews?request_id={request_id}')['items']
        return item['item_id'], receipt

    def book(self, client, name, *, expected=201):
        return client.send('POST', '/paired-handovers', {'shift_id': self.shift, 'book_id': name}, expected=expected)


def resolve(client, item, *, expected=200):
    return client.send('POST', f'/reviews/{item}/resolve', {'conclusion': '方向明确'}, expected=expected)


def dispatch(client, item, desk, *, expected=201):
    return client.send('POST', '/review-transfers', {
        'item_id': item, 'to_desk': desk, 'transfer_id': 'move-x',
    }, expected=expected)


def receive(client, note, *, expected=201):
    return client.send('POST', '/review-transfers/receive', note, expected=expected)


def lose_reply(relay, request):
    with relay.intercept(after_reply=True, drop_success=True) as pause:
        pause.release.set()
        try:
            request(WorkshopClient(relay))
        except RemoteDisconnected:
            expect(pause.entered.is_set(), True)
        else:
            raise AssertionError('expected a successful upstream response to be lost')


def check_fixture(root):
    trial = Trial(root, 'original')
    with trial.running() as (clients, relays):
        left, right = clients['L'], clients['R']
        x, first = trial.sign(left, 'L', 'x')
        y, second = trial.sign(WorkshopClient(relays['R']), 'R', 'x')
        expect(x, y)
        expect(first['members'], second['members'])
        if first['page_id'] == second['page_id']:
            raise AssertionError('fixture must use independent local page numbers')
        with ThreadPoolExecutor(max_workers=1) as pool, relays['R'].intercept() as pause:
            pending = pool.submit(WorkshopClient(relays['R']).send, 'GET', '/reviews')
            pause.wait()
            resolve(left, x)
            pause.release.set()
            expect(pending.result(timeout=10)['items'][0]['status'], 'pending')
        for client, status in ((left, 'resolved'), (right, 'pending')):
            snapshot = client.send('POST', '/handovers', {'shift_id': trial.shift}, expected=201)
            expect(snapshot['entries'][0]['status'], status)
        lose_reply(relays['R'], lambda client: client.send('GET', '/reviews'))
    print('TWO_DESK_FIXTURE_OK')


def check_lifecycle(root):
    trial = Trial(root, 'lifecycle')
    with trial.running(pilot=True) as (clients, relays):
        left, right = clients['L'], clients['R']
        empty = trial.book(left, 'empty')
        expect((empty['desk_cuts'], empty['entries']), ({'L': 0, 'R': 0}, []))
        x, receipt = trial.sign(left, 'L', 'x')
        independent, _ = trial.sign(right, 'R', 'local')
        expect(x, independent)
        note = dispatch(left, x, 'R')
        expect(dispatch(left, x, 'R', expected=200), note)
        resolve(left, x, expected=409)
        expect(left.send('GET', '/reviews/outstanding')['items'], [])
        transit = trial.book(left, 'transit')
        expect(transit['desk_cuts'], {'L': 2, 'R': 1})
        expect([(row['origin'], row['status']) for row in transit['entries']], [
            ({'desk': 'L', 'item_id': x}, 'in_transit'),
            ({'desk': 'R', 'item_id': independent}, 'pending'),
        ])
        accepted = receive(right, note)
        expect(receive(right, note, expected=200), accepted)
        target = accepted['item_id']
        pending = right.send('GET', '/reviews/outstanding')['items']
        expect({item['item_id'] for item in pending}, {target, independent})
        expect(len(pending), 2)
        expect(trial.book(left, 'received')['entries'][0]['status'], 'received_pending')
        dispatch(right, target, 'L', expected=409)
        resolve(right, target)
        lose_reply(relays['L'], lambda client: trial.book(client, 'closed'))
        closed = left.send('GET', '/paired-handovers/closed')
        expect(closed['desk_cuts'], {'L': 2, 'R': 3})
        expect(len(closed['entries']), 2)
        row = closed['entries'][0]
        expect(row['status'], 'resolved')
        expect(row['origin'], {'desk': 'L', 'item_id': x})
        expect(row['receipt'], receipt)
        expect(row['printed']['page_id'], trial.pages['L'])
        expect(row['printed']['text'], receipt['members'][0]['text'])
        expect((row['transfer'], row['receive']), (note, accepted))
        expect((row['resolution']['desk'], row['resolution']['conclusion']), ('R', '方向明确'))
        expect(left.send('GET', '/paired-handovers/transit'), transit)
    with trial.running(pilot=True) as (clients, relays):
        left = clients['L']
        relays['R'].offline.set()
        expect(trial.book(left, 'closed', expected=200), closed)
        expect(left.send('GET', '/paired-handovers/closed'), closed)
        left.send('POST', '/paired-handovers', {'shift_id': 'other', 'book_id': 'closed'}, expected=409)


def check_interleaving(root, source):
    trial = Trial(root, f'from-{source}')
    destination = 'R' if source == 'L' else 'L'
    with trial.running(pilot=True) as (clients, relays):
        origin, target = clients[source], clients[destination]
        x, _ = trial.sign(origin, source, 'x')
        y, _ = trial.sign(origin, source, 'y')
        with ThreadPoolExecutor(max_workers=1) as pool, relays['R'].intercept(after_reply=source == 'R') as pause:
            pending = pool.submit(trial.book, clients['L'], 'crossing')
            pause.wait()
            resolve(origin, y)
            note = dispatch(origin, x, destination)
            accepted = receive(target, note)
            resolve(target, accepted['item_id'])
            pause.release.set()
            result = pending.result(timeout=10)
        cuts = result['desk_cuts']
        positions = (cuts[source], cuts[destination])
        possible = {
            (2, 0): ('pending', 'pending'),
            (3, 0): ('pending', 'resolved'),
            (4, 0): ('in_transit', 'resolved'),
            (4, 1): ('received_pending', 'resolved'),
            (4, 2): ('resolved', 'resolved'),
        }
        if positions not in possible:
            raise AssertionError(f'inconsistent desk cuts: {cuts!r}')
        rows = result['entries']
        expect([row['origin'] for row in rows], [{'desk': source, 'item_id': item} for item in (x, y)])
        x_row, y_row = rows
        expect((x_row['status'], y_row['status']), possible[positions])
        expect(x_row['transfer'], note if cuts[source] == 4 else None)
        expect(x_row['receive'], accepted if cuts[destination] else None)
        if cuts[source] >= 3:
            expect(y_row['resolution']['seq'], 3)
        else:
            expect(y_row['resolution'], None)


def check_outage(root):
    trial = Trial(root, 'outage')
    with trial.running(pilot=True) as (clients, relays):
        left = clients['L']
        relay = relays['R']
        relay.offline.set()
        with ThreadPoolExecutor(max_workers=1) as pool, relay.intercept() as pause:
            pending = pool.submit(trial.book, left, 'retry', expected=503)
            pause.wait()
            item, _ = trial.sign(left, 'L', 'x')
            resolve(left, item)
            pause.release.set()
            pending.result(timeout=10)
        left.send('GET', '/paired-handovers/retry', expected=404)
        relay.offline.clear()
        result = trial.book(left, 'retry')
        expect(result['desk_cuts'], {'L': 2, 'R': 0})
        expect([row['status'] for row in result['entries']], ['resolved'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exercise', action='store_true', help='check the completed trial endpoints')
    options = parser.parse_args()
    with TemporaryDirectory(prefix='paired-review-') as directory:
        root = Path(directory)
        if options.exercise:
            check_lifecycle(root)
            for source in DESKS:
                check_interleaving(root, source)
            check_outage(root)
            print('PAIRED_REVIEW_EXERCISE_OK')
        else:
            check_fixture(root)


if __name__ == '__main__':
    main()
