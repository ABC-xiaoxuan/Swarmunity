import asyncio
import unittest.mock as mock

import zhongling.codex_backend as backend
import zhongling.store as store


def test_codex_options(tmp_path, monkeypatch):
    """
    Check dynamic discovery, persisted overrides and the outbound Codex RPC.

    :param tmp_path: Path, isolated session folder, e.g. '/tmp/sessions'
    :param monkeypatch: MonkeyPatch, pytest overrides, e.g. pytest.MonkeyPatch()

    :return: None
    """
    # Isolate all managed records from the user's dashboard.
    monkeypatch.setattr(store, 'MANAGED_DIR', tmp_path)
    monkeypatch.setattr(store, 'STATE_PATH', tmp_path / 'state')
    monkeypatch.setattr(store, 'ensure_data_dirs', mock.Mock())
    records = store.ManagedStore()
    client = backend.CodexSwarmBackend(records)

    # Simulate a new effort arriving on a later page of model/list.
    levels = ['low', 'persistent', 'future']
    model = {
        'id': 'astra',
        'supportedReasoningEfforts': [{'reasoningEffort': x} for x in levels],
        'defaultReasoningEffort': 'low',
        'serviceTiers': [{'id': 'priority', 'name': 'Fast'}],
    }
    pages = [
        {'data': [{'id': 'hidden', 'hidden': True}], 'nextCursor': 'more'},
        {'data': [model]},
    ]
    client._rpc_call = mock.Mock(side_effect=pages)
    client.refresh_models()
    models, _ = client.get_catalog()
    assert [m['id'] for m in models] == ['astra']
    assert models[0]['efforts'] == levels
    assert client._rpc_call.call_args.args[1]['cursor'] == 'more'

    # Capture turn/start without sending any prompts to a provider.
    client.ensure_started = mock.Mock()
    client.is_alive = mock.Mock(return_value=True)
    records.log_journal = mock.Mock()
    records.remember_cwd = mock.Mock()
    client._rpc_call = mock.Mock(return_value={'thread': {'id': 'test'}})
    with mock.patch.object(backend.threading, 'Thread') as thread:
        client.create_fresh_managed(
            str(tmp_path), model='astra', initial_prompt='check',
            reasoning_effort='persistent', service_tier='priority',
        )

    # Replay the first turn exactly as prepared by send_prompt.
    thread.return_value.start.assert_called_once_with()
    queued = thread.call_args.kwargs
    queued['target'](*queued['args'])
    restored = store.ManagedStore().get('test')
    assert restored.reasoning_effort == 'persistent'
    assert restored.service_tier == 'priority'
    method, params = client._rpc_call.call_args.args
    assert method == 'turn/start'
    assert params['effort'] == 'persistent'
    assert params['serviceTierForTurn'] == 'priority'

    # A retired choice must not reach Codex, and switching clears overrides.
    restored.reasoning_effort = 'retired'
    restored.service_tier = 'retired'
    client._run_turn_start(
        'test', [], 'workspace-write', 'astra', True,
        reasoning_effort=restored.reasoning_effort,
        service_tier=restored.service_tier,
    )
    params = client._rpc_call.call_args.args[1]
    assert params['effort'] == 'low'
    assert 'serviceTierForTurn' not in params

    # A model switch must reset both controls even after a store reload.
    changed = records.patch_record('test', {'model': 'other'})
    assert not changed.reasoning_effort
    assert not changed.service_tier


def test_new_session_routes_speed_only_to_codex(monkeypatch):
    """
    Check the new-session endpoint before the backend starts a worker.

    :param monkeypatch: pytest.MonkeyPatch, runtime stub, e.g. pytest.MonkeyPatch()

    :return: None
    """
    # Capture the backend arguments without starting any external process.
    import zhongling.daemon as daemon
    runtime = mock.Mock()
    backends = {eng: mock.Mock() for eng in ('agy', 'codex', 'opencode', 'kiro')}
    runtime.get_backend.side_effect = lambda eng, ssh_host='': backends[eng]
    monkeypatch.setattr(daemon, 'daemon_runtime', runtime)

    # Forward both controls when creating a Codex session.
    request = daemon.NewManagedReq(
        engine='codex', model='astra', reasoning_effort='persistent',
        service_tier='priority',
    )
    asyncio.run(daemon.create_managed_new(request))
    call = backends['codex'].create_managed.call_args
    assert call.args[6] == 'persistent'
    assert call.kwargs['service_tier'] == 'priority'

    # Other engines must not receive the Codex-specific keyword.
    for engine in ('agy', 'opencode', 'kiro'):
        request = daemon.NewManagedReq(engine=engine, service_tier='priority')
        asyncio.run(daemon.create_managed_new(request))
        call = backends[engine].create_managed.call_args
        assert 'service_tier' not in call.kwargs


def test_codex_models_refresh_guards_and_legacy_fallback(tmp_path, monkeypatch):
    """Verify duplicate-cursor termination, graceful /api/codex/models error fallback, and legacy effort passthrough."""
    import zhongling.daemon as daemon

    monkeypatch.setattr(store, 'MANAGED_DIR', tmp_path)
    monkeypatch.setattr(store, 'STATE_PATH', tmp_path / 'state')
    monkeypatch.setattr(store, 'ensure_data_dirs', mock.Mock())
    records = store.ManagedStore()
    client = backend.CodexSwarmBackend(records)

    # 1) Duplicate nextCursor must terminate cleanly instead of looping forever
    dup_page = {
        'data': [{'id': 'legacy-codex'}],  # no supportedReasoningEfforts on old app-server
        'nextCursor': 'stuck-cursor',
    }
    client._rpc_call = mock.Mock(return_value=dup_page)
    client.refresh_models()
    assert client._rpc_call.call_count == 2  # page 1 + one repeat then breaks
    models, _ = client.get_catalog()
    assert [m['id'] for m in models] == ['legacy-codex']
    assert models[0]['efforts'] == []

    # 2) Legacy model omitting supportedReasoningEfforts still forwards explicit effort
    client.ensure_started = mock.Mock()
    client.is_alive = mock.Mock(return_value=True)
    records.log_journal = mock.Mock()
    records.remember_cwd = mock.Mock()
    client._rpc_call = mock.Mock(return_value={'thread': {'id': 'legacy-t'}})
    with mock.patch.object(backend.threading, 'Thread') as thread:
        client.create_fresh_managed(
            str(tmp_path), model='legacy-codex', initial_prompt='hi',
            reasoning_effort='high',
        )
    queued = thread.call_args.kwargs
    queued['target'](*queued['args'])
    method, params = client._rpc_call.call_args.args
    assert method == 'turn/start'
    assert params['effort'] == 'high'

    # 3) GET /api/codex/models gracefully returns cached models + error when Codex cannot start
    fake_runtime = mock.Mock()
    fake_runtime.codex.ensure_started.side_effect = RuntimeError('codex binary not found')
    fake_runtime.codex.get_catalog.return_value = (models, [])
    monkeypatch.setattr(daemon, 'daemon_runtime', fake_runtime)
    res = asyncio.run(daemon.get_codex_models())
    assert res['models'] == models
    assert 'codex binary not found' in res['error']
