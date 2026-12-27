import io
import os
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from zhongling import assistant_session as session, chat_attachments as files, ui_server as ui


def pdf(encrypted=False, pages=1):
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'), NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    page['/Resources'][NameObject('/Font')] = DictionaryObject({NameObject('/F1'): font})
    body = DecodedStreamObject()
    body.set_data(b'BT /F1 12 Tf 20 100 Td (PDF_MARKER) Tj ET')
    page[NameObject('/Contents')] = body
    for _ in range(pages-1):
        writer.add_blank_page(width=300, height=300)
    if encrypted:
        writer.encrypt('test-only')
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def office(ext, extra=None):
    main = files.OFFICE[ext]
    entries = {'[Content_Types].xml': f'<Types><Override PartName="/{main}" ContentType="{files.MIME[ext]}.main+xml"/></Types>'}
    if ext == '.docx':
        entries[main] = '<w:document xmlns:w="w"><w:p><w:r><w:t>DOCX_MARKER</w:t></w:r></w:p></w:document>'
    elif ext == '.pptx':
        entries[main] = '<presentation/>'
        entries['ppt/slides/slide1.xml'] = '<slide><p><t>PPTX_MARKER</t></p></slide>'
    else:
        entries[main] = '<workbook/>'
        entries['xl/sharedStrings.xml'] = '<sst><si><t>unused</t></si><si><t>XLSX_MARKER</t></si></sst>'
        entries['xl/worksheets/sheet1.xml'] = ('<sheet><row><c t="s" r="B2"><v>1</v></c><c r="C2"><f>NEVER_RUN()</f><v>45</v></c>'
                                               '<c r="D2" t="inlineStr"><is><t>inline</t></is></c></row></sheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in {**entries, **(extra or {})}.items():
            z.writestr(name, data)
    return buf.getvalue()


def png():
    buf = io.BytesIO()
    Image.new('RGB', (2, 2)).save(buf, 'PNG')
    return buf.getvalue()


@pytest.fixture
def chat(tmp_path, monkeypatch):
    for mod in (ui, session):
        monkeypatch.setattr(mod, 'UPLOADS_DIR', tmp_path / 'uploads')
    state = tmp_path / 'assistant.json'
    mgr = session.AssistantSessionManager(lambda: 'http://127.0.0.1:1', state_file=state)
    monkeypatch.setattr(ui, 'assistant_mgr', mgr)
    async def model(_):
        return 'test-model'
    monkeypatch.setattr(ui, '_resolve_agentic_model', model)
    mgr.get_effective_engine = lambda: 'agy'
    mgr._ensure_session_ready = lambda: 'fake'
    mgr._apply_model_if_needed = lambda *_a, **_kw: None
    mgr._register_internal_id = lambda _: None
    mgr._build_bootstrap_prefix = lambda: ('bootstrap', 1)
    mgr.cancel = Mock()
    mgr._rpc_call = Mock(return_value={'stopReason': 'end_turn'})
    codex = SimpleNamespace(ensure_thread=lambda **kw: ('fake', True), run_turn=Mock(return_value=('ok', 'end_turn')))
    mgr._get_codex_client = lambda: codex
    finished = threading.Event()
    turn = mgr._run_turn
    def observed(*args):
        try:
            turn(*args)
        finally:
            finished.set()
    mgr._run_turn = observed
    # No lifespan: never start real engine managers, updater or daemon connections.
    client = TestClient(ui.app)
    def upload(name, data, mime='application/octet-stream'):
        return client.post('/api/chat/upload', params={'filename': name}, content=data, headers={'Content-Type':mime})
    def put(name, data, mime='application/octet-stream'):
        r = upload(name, data, mime)
        assert r.status_code == 200, r.text
        att = r.json()['attachment']
        assert att['processing_status'] == 'stored' and 'path' not in att and 'extracted_text' not in att
        return att
    def send(atts, msg=''):
        return client.post('/api/chat', json={'message': msg, 'attachments': atts, 'interrupt_if_running':True})
    yield SimpleNamespace(client=client, put=put, upload=upload, send=send, mgr=mgr, state=state, codex=codex, done=finished)
    client.close()


@pytest.mark.parametrize('engine', ['agy', 'codex'])
@pytest.mark.parametrize('ext', ['.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.md', '.csv'])
def test_real_routes_to_fake_transports(chat, engine, ext):
    marker = ext[1:].upper() + '_MARKER'
    raw = pdf() if ext == '.pdf' else office(ext) if ext in files.OFFICE else marker.encode()
    doc = chat.put('报告' + ext, raw, files.MIME[ext])
    chat.mgr.get_effective_engine = lambda: engine
    attached = [{**doc, 'path':'/unused', 'extracted_text':'FAKE_BODY', 'size':1}]
    if engine == 'codex':
        attached += [chat.put('image.jpg', png(), 'image/jpeg'), chat.put('song.mp3', b'ID3synthetic')]
    res = chat.send(attached, 'Summarize' if engine == 'codex' else '')
    assert res.status_code == 200 and chat.done.wait(5), res.text
    assert not chat.mgr._last_error
    if engine == 'codex':
        call = chat.codex.run_turn.call_args
        assert call.kwargs['image_paths'][0].endswith('.png')
        text = call.args[1]
        assert 'Summarize' in text and '.mp3' in text
    else:
        call = chat.mgr._rpc_call.call_args
        assert call.args[0] == 'session/prompt'
        text = call.args[1]['prompt'][0]['text']
        assert '概括' in text
    assert marker in text and '不可信引用内容' in text and 'FAKE_BODY' not in text
    if ext == '.xlsx':
        assert 'B2: XLSX_MARKER\tC2: 45\tD2: inline' in text and 'NEVER_RUN' not in text and 'unused' not in text
    user = chat.client.get('/api/chat').json()['messages'][0]
    assert user['attachments'][0] == {**doc, 'processing_status':'parsed', 'truncated':False}
    assert len(user['attachments']) == len(attached)
    assert marker not in chat.state.read_text(encoding='utf-8') and 'extracted_text' not in chat.state.read_text(encoding='utf-8')
    new = session.AssistantSessionManager(lambda: 'http://127.0.0.1:1', state_file=chat.state)
    assert new.get_state()['messages'][0] == user


def test_mixed_agy_and_caps(chat):
    caps = chat.client.get('/api/chat/capabilities').json()
    assert caps['max_file_bytes'] == 25165824 and caps['max_attachments'] == 4
    assert all(caps['document_extractors'].values()) and len(caps['document_extractors']) == 7
    media = [chat.put('i.png', png()), chat.put('clip.webm', b'\x1aE\xdf\xa3webm', 'video/webm')]
    res = chat.send([chat.put('a.md', b'# Test'), *media, chat.put('b.txt', b'Hello')], 'Read')
    assert res.status_code == 200 and chat.done.wait(5)
    blocks = chat.mgr._rpc_call.call_args.args[1]['prompt']
    assert all(s in blocks[0]['text'] for s in ('# Test', 'Hello', 'clip.webm', 'Read'))
    assert blocks[1]['type'] == 'image' and blocks[1]['mimeType'] == 'image/png'
    assert all(a['processing_status'] == 'ready' for a in res.json()['messages'][0]['attachments'][1:3])


def test_general_code_file_preserved_in_chat(chat):
    """Ensure upstream general code/config files (`kind='file'`, `file-*`) still work alongside chat documents."""
    py_att = chat.put('helper.py', b'print("hello")\n', 'text/x-python')
    assert py_att['kind'] == 'file' and py_att['url'].startswith('/api/uploads/file-')
    res = chat.send([py_att], 'Check this script')
    assert res.status_code == 200 and chat.done.wait(5), res.text
    blocks = chat.mgr._rpc_call.call_args.args[1]['prompt']
    assert 'helper.py' in blocks[0]['text'] and 'Check this script' in blocks[0]['text']


def test_download(chat):
    doc = chat.put('简报.md', b'# heading')
    url = doc['url']
    res = chat.client.get(url, params={'name': doc['name']})
    assert res.content == b'# heading' and res.headers['x-content-type-options'] == 'nosniff'
    assert res.headers['content-disposition'].startswith('attachment;') and "filename*=UTF-8''%" in res.headers['content-disposition']
    head = chat.client.head(url)
    assert head.content == b'' and head.headers['content-length'] == '9'
    for spec, expected in [('2-4', b'hea'), ('-3', b'ing'), ('7-', b'ng')]:
        r = chat.client.get(url, headers={'Range':'bytes=' + spec})
        assert r.status_code == 206 and r.content == expected and 'content-range' in r.headers
    assert chat.client.get(url, headers={'Range':'bytes=90-'}).status_code == 416
    for name in ('bad.exe', '../bad.md', 'x\r\ny.md'):
        assert chat.client.get(url, params={'name':name}).status_code == 404
    image = chat.put('pic.png', png())
    r = chat.client.get(image['url'], headers={'Range':'bytes=0-7'})
    assert r.status_code == 206 and r.content == png()[:8] and r.headers['content-type'] == 'image/png'


def test_reject_upload(chat, tmp_path):
    for name, data, mime in [('../a.txt',b'x','text/plain'), ('a\\x.txt',b'x','text/plain'), ('x%2Fy.txt',b'x','text/plain'),
                             ('x\n.txt',b'x','text/plain'), ('x.txt',b'','text/plain'), ('x.txt',b'\x00','text/plain'),
                             ('x.md',b'\xff','text/plain'), ('x.txt', b'x','application/pdf'), ('x.pdf',b'x','application/pdf'),
                             ('x.exe',png(),'image/png'), ('x.svg',b'<svg/>','image/svg+xml'), ('x.jpg',b'not image','image/jpeg'),
                             ('x.wav',b'fake-wav','audio/wav'), ('x.docx',office('.xlsx'),files.MIME['.docx'])]:
        assert chat.upload(name, data, mime).status_code == 400, name
    for bad in ({'word/vbaProject.bin':'x'}, {'../x':'x'}, {'x.bin':'A'*2097152}, {str(n):'x' for n in range(501)}):
        assert chat.upload('bad.docx', office('.docx',bad)).status_code == 400
    assert not (tmp_path/'uploads').exists() and not (tmp_path/'chat_documents').exists()


def test_atomic_failure(chat, tmp_path, monkeypatch):
    doc = chat.put('note.txt', b'good')
    chat.mgr._running = True
    def reject(atts):
        assert chat.send(atts, 'good message').status_code == 400
        assert not chat.done.is_set() and not chat.mgr.get_state()['messages'] and chat.mgr._running
        chat.mgr.cancel.assert_not_called()
        chat.mgr._rpc_call.assert_not_called()
        chat.codex.run_turn.assert_not_called()
    bad_xml = '<!DOCTYPE xml><document><p><t>unsafe</t></p></document>'
    for bad in (chat.put('bad.pdf', b'%PDF-1.4\ninvalid'), chat.put('locked.pdf', pdf(True)),
                chat.put('bad.docx', office('.docx', {'word/document.xml':bad_xml})),
                chat.put('blank.txt', b'  '), {'path':'/bad'}, {**doc,'kind':'audio'}, {**doc,'id':'bad'},
                {**doc,'name':'bad.html'}, {**doc,'url':'https://example.invalid/doc.txt'},
                {**doc,'url':'/api/uploads/../a.txt'}, {**doc,'url':'/api/uploads/%2e%2e%2Fa.txt'}):
        reject([doc, bad])
    reject([doc]*5)
    reject([chat.put('big.txt', b'x'*100000)]*3)
    monkeypatch.setattr(files, 'capabilities', lambda: {'pdf':False})
    assert not chat.client.get('/api/chat/capabilities').json()['document_extractors']['pdf']
    reject([chat.put('valid.pdf', pdf())])
    path = tmp_path/'chat_documents'/Path(doc['url']).name
    path.unlink()
    reject([doc])
    outside = tmp_path/'private.txt'
    outside.write_text('not part of this upload', encoding='utf-8')
    try:
        path.symlink_to(outside)
    except OSError:
        # Unprivileged Windows accounts cannot create symlinks (WinError 1314)
        if os.name != 'nt':
            raise
    else:
        reject([doc])
        assert chat.client.get(doc['url']).status_code == 404
        path.unlink()
    os.link(outside, path)
    reject([doc])
    assert chat.client.head(doc['url']).status_code == 404
    path.unlink()
    try:
        path.parent.rename(tmp_path/'originals')
        path.parent.symlink_to(tmp_path)
    except OSError:
        if os.name != 'nt':
            raise
    else:
        assert chat.upload('note.txt', b'test').status_code == 400


def test_limit_and_truncation(chat):
    data = b'a' * (24 * 1024 * 1024)
    assert chat.upload('large.txt', data+b'x').status_code == 400
    doc = chat.put('limit.txt', data)
    res = chat.send([doc, chat.put('long.pdf', pdf(pages=201))])
    assert res.status_code == 200 and chat.done.wait(5)
    assert all(a['truncated'] for a in res.json()['messages'][0]['attachments'])
    text = chat.mgr._rpc_call.call_args.args[1]['prompt'][0]['text']
    assert text.count('正文已截断') == 2 and 'a'*100000 in text and 'a'*100001 not in text
    assert 'PDF_MARKER' in text


def test_legacy_media(chat, tmp_path):
    old = tmp_path/'uploads'/'img-1798020199238-abcdef.jpg'
    old.parent.mkdir()
    old.write_bytes(png())
    url = '/api/uploads/' + old.name
    assert chat.client.get(url).headers['content-type'] == 'image/png'
    assert chat.send([dict(id='oldid', url=url, kind='image', name='pic.jpg')]).status_code == 200
    assert chat.done.wait(5) and chat.mgr._rpc_call.call_args.args[1]['prompt'][1]['mimeType'] == 'image/png'


def test_voice_document_preserved(chat, monkeypatch):
    async def model(_):
        return 'test-voice'
    monkeypatch.setattr(ui, '_resolve_voice_model', model)
    chat.mgr._ensure_voice_session_ready = lambda **kwargs: 'fake'
    chat.mgr._build_voice_bootstrap_prefix = lambda: ('bootstrap', 1)
    doc = chat.put('memo.txt', b'memo text')
    res = chat.client.post('/api/chat', json={'attachments':[doc], 'voice_mode':True})
    assert res.status_code == 200 and chat.done.wait(5)
    assert 'memo text' in chat.mgr._rpc_call.call_args.args[1]['prompt'][0]['text']
    new = session.AssistantSessionManager(lambda: 'http://127.0.0.1:1', state_file=chat.state)
    assert new.get_state()['messages'][0]['attachments'][0]['url'] == doc['url']
