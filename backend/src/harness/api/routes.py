import asyncio
import base64
import json
import re

from starlette.responses import JSONResponse, Response

from harness.core.utils import text, dump, safe_error
from harness.application.readiness import check as check_readiness
from harness.integrations.failures import ConnectorFailure
from harness.knowledge.projects import Spaces
from harness.persistence.message_reactions import MessageReactions
from harness.scheduling.nightly_dreams import SCHEDULE_ID as DREAM_SCHEDULE_ID


async def dispatch(runtime, method, path, body=None, query=None):
    body = body or {}; query = query or {}; route = re.sub(r'^/api', '', path)
    parts = route.split('/'); id_ = parts[2] if len(parts) > 2 else ''
    try:
        if path == '/health': return JSONResponse({'ok': True, 'runtime': 'local', 'backend': 'python'})
        if path == '/oauth/google/callback':
            await runtime.google.complete_auth(query.get('code', ''), query.get('state', ''))
            return Response('Google connected. Return to the assistant Connections tab.', media_type='text/plain')
        if (route == '/model-accounts' and method == 'GET') or (route in ('/model-accounts/chatgpt', '/model-accounts/opencode') and method == 'POST'):
            from harness.integrations.models import manage_accounts
            result = await manage_accounts(method, route.removeprefix('/model-accounts'), body)
            return JSONResponse(result, headers={'Cache-Control':'no-store'})
        if route == '/models/default' and method == 'PUT':
            model = await runtime.validate_model(body.get('modelId'))
            runtime.store.set_setting('defaultModelId', model)
            return JSONResponse({'defaultModelId':model})
        if route == '/proactivity/settings' and method == 'PUT':
            return JSONResponse(runtime.proactive.save_settings(body))
        if method == 'GET':
            if route == '/models':
                return JSONResponse(await runtime.model_catalog())
            if route == '/spaces': return JSONResponse(Spaces(runtime.store,runtime.workspace).list())
            if re.fullmatch(r'/spaces/[^/]+',route): return JSONResponse(Spaces(runtime.store,runtime.workspace).read(id_,opened=True))
            if route == '/discovery': return JSONResponse({'items': runtime.discovery.items(query.get('kind'), query.get('dismissed') == 'true'), 'settings': runtime.discovery.settings()})
            if route == '/export/catalog': return JSONResponse(runtime.readable_export.catalog())
            if re.fullmatch(r'/context-import-sources/[^/]+', route):
                return JSONResponse(runtime.context_imports.source(id_))
            if route=='/memory-documents': return JSONResponse(runtime.documents.list(int(query.get('offset',0))))
            if re.fullmatch(r'/memory-documents/[^/]+',route): return JSONResponse(runtime.documents.read(id_))
            if route == '/chat-sessions': return JSONResponse({'sessions':runtime.chats.list(query.get('archived')=='true'), 'defaultSessionId':'legacy', 'modelConfigured':bool(runtime.config.api_key or runtime.default_model.startswith('litellm:'))})
            attachment_match = re.fullmatch(r'/chat-sessions/([^/]+)/attachments/([^/]+)', route)
            if attachment_match:
                attachment = await runtime.chat_attachments.resolve(*attachment_match.groups(), runtime.workspace, runtime.check_memory_file)
                return JSONResponse({**{key: value for key,value in attachment.items() if key != 'content'}, 'preview': attachment['content'][:800]})
            if re.fullmatch(r'/chat-sessions/[^/]+/search',route):
                return JSONResponse(runtime.chats.search(id_, query.get('q')))
            message_match = re.fullmatch(r'/chat-sessions/([^/]+)/messages/([^/]+)', route)
            if message_match: return JSONResponse(runtime.chats.message(*message_match.groups()))
            if re.fullmatch(r'/chat-sessions/[^/]+/messages',route):
                page = runtime.chats.messages(id_, query.get('before'), around=query.get('around'))
                MessageReactions(runtime.store).attach(page['messages'])
                runtime.research.attach(page['messages'])
                runtime.chat_turns.attach_approvals(id_, page['messages'])
                page['turns'] = runtime.chat_turns.for_messages([message['id'] for message in page['messages'] if message['role'] == 'user'])
                if query.get('before') is None:
                    page['latestTurn'] = runtime.chat_turns.latest(id_)
                    page['activeTurns'] = runtime.chat_turns.active(id_)
                return JSONResponse(page)
            if re.fullmatch(r'/chat-turns/[^/]+', route):
                turn = runtime.chat_turns.get(id_)
                if not turn: raise ValueError('Chat turn not found')
                return JSONResponse(turn)
            if route == '/workflow-templates': return JSONResponse({'templates':runtime.templates.list()})
            if route == '/playbooks': return JSONResponse({'playbooks': runtime.playbooks.list()})
            if route == '/billing/status': return JSONResponse(runtime.plans.status(runtime))

            if route == '/mcp': return JSONResponse({'connections': await runtime.mcp.status()})
            if route == '/recall/item': return JSONResponse(runtime.recall.read(query.get('kind'), query.get('id')))
            if route == '/home/layout':
                runtime.markdown_search.sync()
                return JSONResponse({**runtime.home.layout_summary(), 'index': runtime.markdown_search.stats()})
            if route == '/home/search':
                return JSONResponse(runtime.markdown_search.search(query.get('q', ''), prefix=query.get('prefix', ''), limit=int(query.get('limit', 10))))
            if route == '/home/file':
                return JSONResponse(runtime.home.read_file(query.get('path', '')))
            if route == '/skills/catalog':
                return JSONResponse({'catalog': runtime.skills_registry.catalog(), 'entries': runtime.skills_registry.catalog_entries()})
            if route == '/connectors/catalog':
                return JSONResponse({'catalog': runtime.connectors_registry.catalog(), 'entries': runtime.connectors_registry.catalog_entries()})
            if route == '/skills/doc':
                return JSONResponse(runtime.skills_registry.load(query.get('name', ''), query.get('reference') or None))
            if route == '/connectors/doc':
                return JSONResponse(runtime.connectors_registry.load(query.get('name', ''), query.get('reference') or None))
            if route == '/self-improvement/status':
                return JSONResponse(runtime.self_improvement.status())
            si_notes_match = re.fullmatch(r'/self-improvement/([^/]+)/notes', route)
            if si_notes_match:
                return JSONResponse(runtime.self_improvement.notes(si_notes_match[1]))
            if route == '/history/index': return JSONResponse(runtime.history_index.status())
            if route == '/people': return JSONResponse(runtime.people.list(query.get('query','')))
            if re.fullmatch(r'/people/[^/]+/lineage',route): return JSONResponse({'lineage':runtime.people.lineage(id_)})
            if route == '/repairs': return JSONResponse({'repairs':runtime.repairs.list()})
            if route == '/freshness': return JSONResponse({'reports':[json.loads(r[0]) for r in runtime.store.db.execute('SELECT report FROM freshness_reports ORDER BY created_at DESC LIMIT 50')]})
            if route == '/status': return JSONResponse(dict(local=True, backend='python', runtimeId=runtime.instance_id, model=runtime.default_model,
                activity=dict(activeTasks=len(runtime.active), chatBusy=runtime.chat_busy, queuedTasks=runtime.store.task_counts().get('queued', 0)),
                capabilities=dict(browser=await runtime.browser.status(), google=await runtime.google.status(), workspace=True, docker=runtime.config.docker_enabled),
                budget=dict(dailyTokenLimit=runtime.config.daily_token_limit, perRunReservation=runtime.config.run_token_reservation, summary=runtime.store.usage_summary(), usage=runtime.store.list_usage())))
            if route == '/history': return JSONResponse({'messages': runtime.store.list_messages(500)})
            if route == '/memories': return JSONResponse(dict(memories=runtime.store.list_memories(query.get('query')), revision=runtime.store.revision()))
            if re.fullmatch(r'/memories/[^/]+/lineage', route): return JSONResponse({'lineage': runtime.store.memory_lineage(id_)})
            if route == '/memory/files': return JSONResponse(await runtime.project_memory())
            if route == '/workflows': return JSONResponse({'workflows': [runtime.workflow_view(w) for w in runtime.store.list_workflows()]})
            if re.fullmatch(r'/workflows/[^/]+', route):
                workflow = runtime.store.get_workflow(id_)
                if not workflow: raise ValueError('Workflow not found')
                return JSONResponse(runtime.workflow_view(workflow))
            if route == '/tasks':
                tasks = runtime.store.task_page(status=query.get('status'), parent_id=query.get('parentId'),
                                               query=query.get('q', ''), before=query.get('before'), limit=query.get('limit', 100))
                tasks['tasks'] = [runtime.task_controls(task) for task in tasks['tasks']]
                return JSONResponse({**tasks, 'counts': runtime.store.task_counts()})
            if re.fullmatch(r'/tasks/[^/]+', route):
                return JSONResponse(runtime.inspect_task(id_))
            if route == '/approvals':
                task_id = query.get('taskId')
                if task_id and not runtime.store.get_task(task_id): raise ValueError('Task not found')
                return JSONResponse(runtime.store.approval_page(task_id=task_id, blocking=query.get('blocking') == 'true',
                                                                before=query.get('before'), limit=query.get('limit', 100)))
            if re.fullmatch(r'/approvals/[^/]+', route):
                approval = runtime.store.get_approval(id_)
                if not approval: raise ValueError('Approval not found')
                return JSONResponse(approval)
            if re.fullmatch(r'/notifications/[^/]+', route):
                receipt = runtime.store.get_notification(id_)
                if not receipt: raise ValueError('Inbox receipt not found')
                return JSONResponse(runtime.nightly_dreams.notification(receipt))
            if re.fullmatch(r'/events/[^/]+', route):
                event = runtime.store.get_event(id_)
                if not event: raise ValueError('Activity event not found')
                return JSONResponse(event)
            if route == '/notifications':
                return JSONResponse({'notifications': runtime.nightly_dreams.notifications()})
            if route == '/hooks':
                return JSONResponse({'hooks': runtime.hooks.list(goal_id=query.get('goalId'), status=query.get('status'))})
            if route == '/schedules':
                return JSONResponse({'schedules': runtime.store.list_schedules(goal_id=query.get('goalId'))})
            for name, getter in [('goals', runtime.store.list_goals), ('events', runtime.store.list_events)]:
                if route == '/' + name: return JSONResponse({name: getter()})
            if route == '/connections': return JSONResponse({'google': await runtime.google.status(), 'providers':await runtime.providers.status()})
            if route == '/google/sheets': return JSONResponse(await runtime.sheets.list())
            if route == '/browser/status':
                status = await runtime.browser.status()
                return JSONResponse({**status, 'manualLoginAvailable': not runtime.config.container_mode,
                                     'manualViewerAvailable': runtime.config.container_mode and bool(status.get('available'))})
            if route == '/browser/tabs': return JSONResponse({'tabs': await runtime.browser.tabs()})
            if route == '/browser/snapshot': return JSONResponse(await runtime.browser.snapshot(query.get('tabId', '')))
            if route == '/browser/screenshot': return Response(base64.b64decode((await runtime.browser.screenshot(query.get('tabId', '')))['base64']), media_type='image/png')
            if route == '/files':
                runtime.check_memory_file(query.get('path',''))
                return JSONResponse({'entries': [{**e, 'type': 'directory' if e['directory'] else 'file'} for e in await runtime.workspace.list(query.get('path', ''))]})
            if route in ('/files/read', '/files/download'):
                path_ = query.get('path', ''); runtime.check_memory_file(path_); file = await runtime.workspace.read(path_)
                if route.endswith('download'): return Response(file['content'], media_type='application/octet-stream', headers={'Content-Disposition': 'attachment; filename="artifact.txt"'})
                sources = runtime.research.report_sources(path_)
                if sources is not None:
                    file = {**file, 'reportSources': sources}
                return JSONResponse(file)
            if route == '/settings': return JSONResponse(runtime.nightly_dreams.settings())
            if route == '/proactivity/settings': return JSONResponse(runtime.proactive.load_settings())
            if route == '/proactivity/handoffs':
                raw_limit = query.get('limit', '50')
                try:
                    limit = int(raw_limit)
                except (TypeError, ValueError):
                    raise ValueError('limit must be an integer between 1 and 500') from None
                decision_filter = query.get('decision') or None
                return JSONResponse({'handoffs': runtime.proactive.list_decisions(limit=limit, decision=decision_filter)})
        if method == 'POST':
            if route in ('/tasks','/workflows','/schedules') or (route == '/hooks' and 'eventId' in body) or re.fullmatch(r'/goals/[^/]+/run', route):
                job_model = body.get('modelId', runtime.default_model)
                if job_model != runtime.config.model:
                    await runtime.validate_model(job_model)
                body = {**body, 'modelId':job_model}
            if route == '/spaces': return JSONResponse(Spaces(runtime.store,runtime.workspace).save(body,owner=True),201)
            if route == '/discovery/settings': return JSONResponse(runtime.discovery.configure(body))
            if re.fullmatch(r'/discovery/[^/]+/feedback', route): return JSONResponse(runtime.discovery.feedback(id_, body.get('feedback')))
            if re.fullmatch(r'/discovery/[^/]+/discuss', route): return JSONResponse(runtime.discovery.discuss(id_))
            if route == '/export/preview': return JSONResponse(runtime.readable_export.preview(body.get('selection')))
            if route == '/export/download': return JSONResponse(runtime.readable_export.download(body.get('selection'), body.get('digest')))
            if route == '/readiness':
                return JSONResponse(await check_readiness(runtime, body.get('check', 'local'),
                    allow_model_usage=body.get('allowModelUsage'), connector_id=body.get('connectorId')))
            if route == '/context-imports/preview':
                return JSONResponse(runtime.context_imports.preview(body))
            if route == '/context-imports':
                receipt = runtime.context_imports.commit(body)
                projected = await runtime.project_memory()
                return JSONResponse({**receipt, 'projectionPending': 'error' in projected}, 200 if receipt['repeated'] else 201)
            if route=='/memory-documents':
                runtime.documents.check_workspace(runtime.workspace,body.get('path'),nightly=bool(body.get('id')))
                document=runtime.documents.save(body,owner=True,privacy_revision=body.get('privacyRevision'))
                runtime.privacy_epoch+=1
                await runtime.project_memory()
                return JSONResponse({**document,'projectionPending':bool(runtime.store.get_setting('memoryProjectionStale'))},201)
            if re.fullmatch(r'/chat-sessions/[^/]+/attachments',route):
                return JSONResponse(await runtime.chat_attachments.create(id_, body, runtime.workspace, runtime.check_memory_file),201)
            if route == '/chat-sessions': return JSONResponse(runtime.chats.create(body),201)
            reaction_match = re.fullmatch(r'/chat-sessions/([^/]+)/messages/([^/]+)/reaction', route)
            if reaction_match:
                if set(body) != {'reaction'}:
                    raise ValueError('Provide exactly one reaction name or null to remove it')
                runtime.chats.active(reaction_match[1])
                return JSONResponse(MessageReactions(runtime.store).set_user(*reaction_match.groups(), body['reaction']))
            if route == '/workflow-templates': return JSONResponse(runtime.templates.save(body),201)
            if re.fullmatch(r'/playbooks/[^/]+/launch', route):
                return JSONResponse(await runtime.launch_playbook(id_, body), 201)
            if route == '/billing/entitlement':
                return JSONResponse(runtime.plans.activate(str(body.get('token', '')), runtime))
            if route == '/mcp': return JSONResponse(await runtime.mcp.save(body), 201)
            mcp_match = re.fullmatch(r'/mcp/([^/]+)/(test|grants)', route)
            if mcp_match:
                if mcp_match[2] == 'test': return JSONResponse(await runtime.mcp.discover(mcp_match[1]))
                return JSONResponse(await runtime.mcp.grant(mcp_match[1], body))

            if route == '/recall/search': return JSONResponse(runtime.recall.search(body.get('query')))
            if route == '/google/sheets': return JSONResponse(await runtime.sheets.register(body), 201)
            if route == '/google/sheets/search': return JSONResponse(await runtime.sheets.search(body.get('query', ''), body.get('pageToken')))
            sheet_match = re.fullmatch(r'/google/sheets/([^/]+)/(tabs|read|propose)', route)
            if sheet_match:
                identifier, action = sheet_match.groups()
                if action == 'tabs': return JSONResponse(await runtime.sheets.tabs(identifier, body.get('offset', 0)))
                if action == 'read': return JSONResponse(await runtime.sheets.read(identifier, body.get('range')))
                if set(body) - {'range', 'values'}: raise ValueError('Invalid sheet update proposal')
                return JSONResponse(await runtime.propose_action('sheets.update', {**body, 'sheetId': identifier}, 'Update the reviewed Google Sheets range'), 201)
            if route == '/history/search': return JSONResponse(await runtime.search_history(text(body.get('query')),body.get('semantic') is True))
            if route == '/people': return JSONResponse(runtime.people.save(body),201)
            if route == '/people/relationships': return JSONResponse(runtime.people.relate(body),201)
            if route == '/repairs': return JSONResponse(runtime.repairs.create(text(body.get('kind'),'other'),text(body.get('subject')),text(body.get('description'))),201)
            if route == '/freshness/verify': return JSONResponse(await runtime.freshness.verify(text(body.get('text')),max_age_seconds=body.get('maxAgeSeconds',600)))
            if re.fullmatch(r'/connections/(slack|mastodon|shopify|homeassistant)/authorize',route):
                return JSONResponse(await runtime.providers.connect_token(id_,body.get('token')))
            if re.fullmatch(r'/connections/(slack|mastodon|shopify|homeassistant)/read',route):
                return JSONResponse({'result':await runtime.providers.read(id_,text(body.get('action')),body)})
            if route == '/workflows': return JSONResponse(runtime.create_workflow(body), 202)
            if re.fullmatch(r'/workflows/[^/]+/cancel', route):
                if not runtime.store.get_workflow(id_): raise ValueError('Workflow not found')
                return JSONResponse(runtime.cancel_task(id_))
            if re.fullmatch(r'/workflows/[^/]+/retry', route): return JSONResponse(runtime.retry_workflow(id_), 202)
            if re.fullmatch(r'/chat-turns/[^/]+/dashboard', route):
                dashboard = runtime.dashboards.get(id_)
                return JSONResponse(await dashboard.poll(body) if dashboard else {'closed': True})
            if route in ('/chat', '/chat-turns'):
                await runtime.validate_chat_model(body)
                turn, worker = runtime.submit_chat(body)
                if route == '/chat-turns': return JSONResponse(turn, 202)
                if worker: await asyncio.shield(worker)
                turn = runtime.chat_turns.get(turn['id'])
                if turn['status'] == 'failed': raise ValueError(turn['error'])
                if turn['status'] != 'succeeded': return JSONResponse(turn, 409)
                return JSONResponse({**turn, 'message': runtime.chat_turns.message_content(turn['assistantMessageId'])})
            if re.fullmatch(r'/chat-turns/[^/]+/cancel', route):
                return JSONResponse(await runtime.cancel_chat(id_, body.get('expectedStatus')))
            if route == '/memories':
                memory = runtime.store.save_memory(dict(text=text(body.get('text')), kind=body.get('kind') or 'fact', source='user', provenance='explicit'))
                await runtime.project_memory(); return JSONResponse(memory, 201)
            if re.fullmatch(r'/memories/[^/]+/forget', route): return JSONResponse(await runtime.forget(id_, body.get('includeSourceMessages') is True))
            if route == '/memory/search':
                query_ = text(body.get('query')).strip()
                if not query_: raise ValueError('Search query required')
                if body.get('semantic') is not True: return JSONResponse({'memories': runtime.store.list_memories(query_), 'mode': 'keyword'})
                memories = runtime.store.list_memories()
                response = await runtime.model(f'Select up to 10 existing memory IDs relevant in meaning to: {query_}. Return ONLY a JSON array of IDs.', dump(memories)[:20000], read_only=True, no_tools=True)
                ids = json.loads(re.sub(r'^```(?:json)?\s*|\s*```$', '', response))
                if not isinstance(ids, list): raise ValueError('Semantic search returned an invalid selection')
                return JSONResponse({'memories': [m for m in memories if m['id'] in ids[:10]], 'mode': runtime.default_model+'-ranked', 'scope': 'saved memories'})
            if route == '/goals':
                steps=runtime.steps(body.get('steps'), creating=True)
                if any(s.get('status')=='completed' for s in steps): raise ValueError('Step completion requires supporting evidence')
                return JSONResponse(runtime.store.create_goal(dict(title=body.get('title'), description=body.get('description',''), steps=steps,parentId=body.get('parentId'))), 201)
            if re.fullmatch(r'/goals/[^/]+/run', route):
                goal = next((g for g in runtime.store.list_goals() if g['id'] == id_ and g['status'] == 'active'), None)
                if not goal: raise ValueError('Active goal not found')
                return JSONResponse(runtime.store.create_task(dict(prompt='Advance this goal using actual tools. Do not mark steps complete without evidence. ' + dump(goal), kind='goal', goalId=id_, modelId=job_model)), 202)
            if route == '/schedules': return JSONResponse(runtime.create_schedule(body), 201)
            if route == '/proactivity/run':
                slot = body.get('slot', 'morning_brief')
                prompt_text = runtime.proactive.load_slot_prompt(slot)
                observed_urls = body.get('observedUrls')
                if observed_urls is None:
                    observed_urls = ()
                elif not isinstance(observed_urls, (list, tuple)) or any(not isinstance(u, str) for u in observed_urls):
                    raise ValueError('observedUrls must be a list of URL strings')
                result = runtime.proactive.evaluate_and_record(
                    slot,
                    body.get('text', ''),
                    source_kind=body.get('sourceKind', 'proactive'),
                    source_id=body.get('sourceId', ''),
                    goal_id=body.get('goalId'),
                    previous_fingerprint=body.get('previousFingerprint'),
                    observed_urls=tuple(observed_urls),
                    observed_at=body.get('observedAt'),
                    require_sources=bool(body.get('requireSources', False)),
                    held_back_reason=body.get('heldBackReason'),
                    no_reply_needed=bool(body.get('noReplyNeeded', False)),
                    now=body.get('now'),
                )
                return JSONResponse({**result, 'promptLength': len(prompt_text)})
            if route == '/tasks': return JSONResponse(runtime.store.create_task(dict(modelId=job_model, prompt=text(body.get('prompt')), kind='dream' if body.get('kind') == 'dream' else 'task')), 202)
            if re.fullmatch(r'/tasks/[^/]+/cancel', route): return JSONResponse(runtime.cancel_task(id_))
            if re.fullmatch(r'/tasks/[^/]+/retry', route):
                return JSONResponse(runtime.retry_task(id_), 202)
            if route == '/actions': return JSONResponse(await runtime.propose_action(text(body.get('kind')), body.get('payload'), text(body.get('summary'))), 201)
            if re.fullmatch(r'/approvals/[^/]+/decision', route):
                if body.get('decision') not in ('approved', 'rejected'): raise ValueError('Invalid approval decision')
                approval = runtime.store.decide_approval(id_, body['decision'], text(body.get('expectedDigest')))
                if approval['status'] == 'approved': return JSONResponse(await runtime.execute_action(approval))
                runtime.resume_task(approval['taskId']); return JSONResponse(approval)
            if re.fullmatch(r'/approvals/[^/]+/reconcile', route):
                approval = runtime.store.reconcile_action(id_, body.get('outcome'), text(body.get('evidence')))
                runtime.store.append_event('action.reconciled', {'approvalId': id_, 'outcome': approval['status'], 'verifiedBy': 'user'}, approval['taskId'])
                runtime.resume_task(approval['taskId']); return JSONResponse(approval)
            if re.fullmatch(r'/notifications/[^/]+/read', route): runtime.store.mark_read(id_); return JSONResponse({'ok': True})
            if route == '/browser/launch':
                visible = body.get('visible') is True
                if visible and runtime.config.container_mode:
                    return JSONResponse({'error': 'Manual browser sign-in is unavailable in this Docker setup.'}, 409)
                return JSONResponse(await runtime.browser.launch(visible=visible))
            if route.startswith('/browser/manual/') and runtime.config.container_mode:
                from harness.integrations.browser import ManualBrowserError
                operation = route.removeprefix('/browser/manual/')
                try:
                    if operation == 'start':
                        return JSONResponse(await runtime.browser.begin_manual(text(body.get('tabId'))))
                    if operation == 'frame':
                        return JSONResponse(await runtime.browser.manual_frame(body.get('lease')))
                    if operation == 'input':
                        await runtime.browser.manual_input(body.get('lease'), body)
                        return JSONResponse({'ok': True})
                    if operation == 'end':
                        await runtime.browser.end_manual(body.get('lease'))
                        return JSONResponse({'ok': True})
                except ManualBrowserError as error:
                    return JSONResponse({'error': str(error)}, 409)
                except Exception:
                    return JSONResponse({'error': 'Manual browser control is unavailable. Open a public page and try again.'}, 400)
            if route == '/browser/close': await runtime.browser.close(); return JSONResponse({'ok': True})
            if route == '/browser/navigate': return JSONResponse(await runtime.browser.navigate(text(body.get('url'))))
            if route == '/files':
                if text(body.get('path')).startswith('memory/'): raise ValueError('Managed memory files must be edited in Memory')
                return JSONResponse(await runtime.workspace.write(text(body.get('path')), text(body.get('content')),
                                          expected_sha256=body.get('expectedSha256')), 201)
            if route == '/connections/google/start': return JSONResponse({'url': runtime.google.begin_auth()['url']})
            if route == '/context/compact': return JSONResponse(await runtime.compact_history(body.get('sessionId','legacy')))
            si_run_match = re.fullmatch(r'/self-improvement/([^/]+)/run', route)
            if si_run_match:
                return JSONResponse(await runtime.self_improvement.run_job(si_run_match[1]))
            if route == '/dreams/apply':
                task_id = text(body.get('taskId')); task = runtime.store.get_task(task_id); snapshot = runtime.store.get_setting(f'dream:{task_id}')
                if not task or task['kind'] != 'dream' or task['status'] != 'completed' or not snapshot: raise ValueError('Completed dream required')
                memory = runtime.store.save_memory(dict(text=text(body.get('text')), source=f'dream:{task_id}:user-approved', sourceIds=snapshot['sourceMessageIds'] or [task_id], provenance='explicit', expectedRevision=snapshot['revision']))
                await runtime.project_memory(); return JSONResponse(memory, 201)
            if route == '/hooks':
                if 'eventId' in body:
                    key = text(body.get('eventId'))
                    if not re.fullmatch(r'[\w.-]{1,100}', key, flags=re.ASCII): raise ValueError('A stable eventId is required')
                    return JSONResponse(runtime.store.create_task(dict(id=f'hook-{key}', modelId=job_model, prompt=text(body.get('prompt')), kind='task')), 202)
                return JSONResponse(runtime.hooks.create(body), 201)
            hook_match = re.fullmatch(r'/hooks/([^/]+)/(dry-run|enable|disable)', route)
            if hook_match:
                hook_id, hook_action = hook_match.groups()
                if hook_action == 'dry-run':
                    probe = body.get('probeResult', body.get('observedText', ''))
                    return JSONResponse(runtime.hooks.dry_run(hook_id, text(probe)))
                if hook_action == 'enable':
                    return JSONResponse(runtime.hooks.enable(hook_id))
                return JSONResponse(runtime.hooks.disable(hook_id))
        if method == 'PATCH':
            if re.fullmatch(r'/chat-sessions/[^/]+',route):
                if body.get('archived') is True and runtime.chat_turns.has_active(id_):
                    return JSONResponse({'error':'Wait for active and queued replies before archiving this conversation'},409)
                return JSONResponse(runtime.chats.update(id_,body))

            if route == '/google/sheets/discovery': return JSONResponse(await runtime.sheets.discovery(body.get('enabled')))
            if re.fullmatch(r'/people/[^/]+',route): return JSONResponse(runtime.people.save(body,id_))
            if re.fullmatch(r'/repairs/[^/]+',route): return JSONResponse(runtime.repairs.transition(id_,body))
            if re.fullmatch(r'/memories/[^/]+', route):
                memory = runtime.store.update_memory(id_, dict(text=text(body.get('text')), source='user-correction', provenance='explicit', expectedRevision=body.get('expectedRevision')))
                runtime.privacy_epoch+=1
                runtime.repairs.create('correction','memory:'+id_,'User corrected a saved claim. Review related goals, summaries and derived advice; record evidence when repaired.')
                await runtime.project_memory(); return JSONResponse(memory)
            if re.fullmatch(r'/spaces/[^/]+',route): return JSONResponse(Spaces(runtime.store,runtime.workspace).save({**body,'id':id_},owner=True))
            if re.fullmatch(r'/goals/[^/]+', route):
                if 'steps' in body and any(s.get('status')=='completed' for s in runtime.steps(body['steps'])): raise ValueError('Step completion requires supporting evidence')
                return JSONResponse(runtime.store.update_goal(id_,body))
            if re.fullmatch(r'/hooks/[^/]+', route):
                return JSONResponse(runtime.hooks.update(id_,body))
            if route == '/settings': return JSONResponse(runtime.nightly_dreams.configure(body))
        if method == 'DELETE':
            attachment_match = re.fullmatch(r'/chat-sessions/([^/]+)/attachments/([^/]+)', route)
            if attachment_match: return JSONResponse(runtime.chat_attachments.remove(*attachment_match.groups()))
            if re.fullmatch(r'/context-import-sources/[^/]+', route):
                runtime.context_imports.forget(id_)
                runtime.privacy_epoch += 1
                projected = await runtime.project_memory()
                return JSONResponse({'deleted': True, 'projectionPending': 'error' in projected})
            if re.fullmatch(r'/memory-documents/[^/]+',route):
                result=runtime.documents.remove(id_,body.get('expectedRevision',int(query.get('expectedRevision',-1)))); runtime.privacy_epoch+=1
                await runtime.project_memory()
                return JSONResponse({**result,'projectionPending':bool(runtime.store.get_setting('memoryProjectionStale'))})
            if re.fullmatch(r'/workflow-templates/[^/]+',route): return JSONResponse({'deleted':runtime.templates.delete(id_)})
            if route == '/billing/entitlement': return JSONResponse(runtime.plans.deactivate(runtime))
            if re.fullmatch(r'/mcp/[^/]+', route): return JSONResponse(await runtime.mcp.remove(id_))
            sheet_match = re.fullmatch(r'/google/sheets/([^/]+)', route)
            if sheet_match: return JSONResponse(await runtime.sheets.remove(sheet_match[1]))
            if re.fullmatch(r'/people/[^/]+',route): runtime.people.remove(id_); return JSONResponse({'deleted':True})
            if re.fullmatch(r'/people/relationships/[^/]+',route):
                runtime.store.db.execute('DELETE FROM people_edges WHERE id=?',(parts[3],)); return JSONResponse({'deleted':True})
            if re.fullmatch(r'/connections/(slack|mastodon|shopify|homeassistant)',route): return JSONResponse(await runtime.providers.disconnect(id_))
            if re.fullmatch(r'/memories/[^/]+', route): return JSONResponse(await runtime.forget(id_))
            if re.fullmatch(r'/goals/[^/]+', route): return JSONResponse(runtime.store.delete_goal(id_))
            if re.fullmatch(r'/hooks/[^/]+', route): return JSONResponse(runtime.hooks.delete(id_))
            if re.fullmatch(r'/schedules/[^/]+', route):
                if id_ == DREAM_SCHEDULE_ID:
                    runtime.nightly_dreams.configure({'nightlyDreamEnabled': False})
                else:
                    runtime.store.delete_schedule(id_)
                return JSONResponse({'deleted': True})
            if route == '/connections/google': await runtime.google.disconnect(); return JSONResponse({'ok': True})
        return JSONResponse({'error': 'Not found'}, 404)
    except ConnectorFailure as error:
        status = {'throttled': 429, 'unavailable': 503, 'network': 502, 'malformed': 502}.get(error.category, 400)
        return JSONResponse(error.public(), status)
    except Exception as error:
        message = safe_error(error)
        status = 409 if re.search(r'revision conflict|already|expired|changed|pending|digest mismatch', message, re.I) else 404 if re.search(r'not found', message, re.I) else 429 if 'budget' in message.lower() else 400
        return JSONResponse({'error': message}, status)
