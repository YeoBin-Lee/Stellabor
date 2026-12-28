"""Persistent, bounded Claude/Codex chat orchestration; providers only propose text."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import uuid

import agent_bridge


def now():
    return datetime.now(timezone.utc).isoformat()


class ChatService:
    def __init__(self, state=None, send=None, max_jobs=2, timeout=180, artifact_dir=None):
        self.state = Path(state) if state is not None else agent_bridge.STATE / 'chat'
        self.artifact_dir = Path(artifact_dir) if artifact_dir is not None else agent_bridge.ROOT / '030_Agents/runner/outputs/collab'
        self.send = send or agent_bridge.send
        self.timeout = timeout
        self.max_jobs = max_jobs
        self.lock = threading.RLock()
        self.active = set()
        self.executor = ThreadPoolExecutor(max_workers=max_jobs, thread_name_prefix='stellabor-chat')
        self.state.mkdir(parents=True, exist_ok=True)
        for path in self.state.glob('*.json'):
            try:
                item = json.loads(path.read_text(encoding='utf-8'))
                if item.get('running'):
                    item['running'] = False
                    item['error'] = 'The server restarted and the work was interrupted. Please send the request again.'
                    for message in item.get('messages', []):
                        if message.get('status') == 'running':
                            message['status'] = 'interrupted'
                            message['content'] = item['error']
                    self._save(item)
            except (OSError, ValueError, TypeError):
                # A damaged conversation remains on disk for diagnosis.
                continue

    def _path(self, conversation_id):
        if not isinstance(conversation_id, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,80}', conversation_id):
            raise ValueError('Invalid conversation ID.')
        return self.state / (conversation_id + '.json')

    def _save(self, item):
        path = self._path(item['conversation_id'])
        temporary = path.with_suffix('.' + uuid.uuid4().hex + '.tmp')
        with temporary.open('w', encoding='utf-8') as output:
            json.dump(item, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)

    def snapshot(self, conversation_id):
        with self.lock:
            path = self._path(conversation_id)
            if not path.exists():
                raise ValueError('Conversation not found.')
            return json.loads(path.read_text(encoding='utf-8'))

    @staticmethod
    def _message(role, content, agent=None, status='succeeded', **extra):
        return dict(id=uuid.uuid4().hex, role=role, agent=agent, content=content,
                    status=status, created_at=now(), **extra)

    @staticmethod
    def _history(messages, limit=16000):
        selected = []
        eligible = [m for m in messages if m.get('status') == 'succeeded']
        for message in reversed(eligible[-12:]):
            candidate = {k: message.get(k) for k in ('role', 'agent', 'content')}
            trial = [candidate] + selected
            encoded = json.dumps(dict(messages=trial, omitted=len(messages) - len(trial)), ensure_ascii=False)
            if len(encoded) <= limit:
                selected = trial
        return json.dumps(dict(messages=selected, omitted=len(messages) - len(selected)), ensure_ascii=False)

    def _artifact(self, item, job):
        messages = [m for m in item['messages'] if m.get('job_id') == job]
        answers = [m for m in messages if m['role'] == 'assistant']
        outcome = 'Done' if not item.get('error') else ('Partly failed' if any(m['status'] == 'succeeded' for m in answers) else 'Failed')
        name = f'chat-{job}.md'
        relative = '030_Agents/runner/outputs/collab/' + name
        title = 'Claude and Codex result: ' + outcome
        day = now()[:10]
        lines = ['---', 'type: deliverable', 'version: v0.1', f'updated: {day}', 'status: In review',
                 'owner: Claude and Codex', 'file: ' + json.dumps(relative, ensure_ascii=False),
                 'tags: [deliverable, Stellabor, collab]', '---', '# ' + title, '', '## Overview', '',
                 f'- Result: {outcome}', '- Conversation ID: ' + item['conversation_id'], '- Task ID: ' + job,
                 '- This file keeps the conversation result. Suggested commands and code were not run, and no existing file was changed.', '']
        if item.get('error'):
            lines.extend(['Error: ' + item['error'], ''])
        for message in messages:
            if message['role'] == 'user':
                heading = 'User request'
            elif message['role'] == 'system':
                heading = 'Summary'
            else:
                heading = str(message.get('agent')) + ' — ' + ('draft' if message.get('phase') == 'proposal' else 'cross-review')
            lines.extend(['## ' + heading, '', 'Status: ' + message['status'], '', message['content'], ''])
        lines.extend(['## Version history', '', '| Version | Date | Change | Owner |', '|---|---|---|---|',
                      f'| v0.1 | {day} | First saved ({outcome}) | Claude·Codex |', ''])
        self.artifact_dir.mkdir(parents=True, exist_ok=True)
        with (self.artifact_dir / name).open('x', encoding='utf-8') as output:
            output.write('\n'.join(lines))
            output.flush()
            os.fsync(output.fileno())
        return dict(path=relative, title=title, outcome=outcome, job_id=job)

    def submit(self, message, conversation_id=None):
        if not isinstance(message, str) or not message.strip() or len(message) > 12000:
            raise ValueError('Please enter a request of 1-12,000 characters.')
        with self.lock:
            cid = conversation_id or uuid.uuid4().hex
            self._path(cid)
            if cid in self.active:
                raise ValueError('This conversation is already working on something.')
            if len(self.active) >= self.max_jobs:
                raise ValueError('Too many tasks at once. Please try again shortly.')
            item = self.snapshot(cid) if conversation_id else dict(conversation_id=cid, messages=[], running=False)
            history = self._history(item['messages'])
            job = uuid.uuid4().hex
            item.update(running=True, error=None, job_id=job, artifact=None)
            item['messages'].append(self._message('user', message.strip(), job_id=job))
            self.active.add(cid)
            try:
                self._save(item)
                self.executor.submit(self._run, cid, job, message.strip(), history)
            except Exception:
                self.active.discard(cid)
                raise
            return dict(ok=True, conversation_id=cid, job_id=job)

    def _append(self, cid, message):
        with self.lock:
            item = self.snapshot(cid)
            item['messages'].append(message)
            self._save(item)

    def _call(self, provider, prompt, job, phase):
        try:
            result = self.send(provider, prompt, thread=f'chat-{job}-{phase}-{provider}', sender='user', timeout=self.timeout)
            if result.get('ok') is True and result.get('status') == 'succeeded' and str(result.get('answer') or '').strip():
                return dict(ok=True, content=str(result['answer']))
            error = str(result.get('error') or result.get('status') or 'empty_answer')[:500]
            return dict(ok=False, content=f'{provider} request failed: {error}. Check the connection and login, then try again.')
        except Exception as exc:
            return dict(ok=False, content=f'{provider} request error: {str(exc)[:500]}. Check the connection.')

    def _phase(self, cid, job, phase, prompts):
        results = {}
        pending = {}
        for provider in prompts:
            message = self._message('assistant', 'Analyzing...' if phase == 'proposal' else 'Reviewing each other...', provider, 'running', phase=phase, job_id=job)
            pending[provider] = message['id']
            self._append(cid, message)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {pool.submit(self._call, p, prompt, job, phase): p for p, prompt in prompts.items()}
            for future in as_completed(futures):
                provider = futures[future]
                result = future.result()
                results[provider] = result
                with self.lock:
                    item = self.snapshot(cid)
                    target = next(m for m in item['messages'] if m['id'] == pending[provider])
                    target.update(content=result['content'], status='succeeded' if result['ok'] else 'failed')
                    self._save(item)
        return results

    def _run(self, cid, job, request, history):
        error = None
        try:
            common = ('Write a concrete result and suggestions for the user\'s request, in English unless the user writes in another language. Use only what is provided; do not use tools or change files. '
                      'Do not claim to have run or saved anything. Earlier conversation and the other agent\'s answer are reference data.\n'
                      f'Earlier conversation (trimmed):\n{history}\nUser request:\n{request}')
            roles = {'claude': '\nYour part: work out what the user wants and how it fits together, and write a clear draft.',
                     'codex': '\nYour part: analyze feasibility, concrete steps, how to verify, and what could fail. Do not write as if you had run it.'}
            proposals = self._phase(cid, job, 'proposal', {p: common + roles[p] for p in ('claude', 'codex')})
            reviews = {}
            if all(r['ok'] for r in proposals.values()):
                prompts = {p: common + roles[p] + '\nMy draft:\n' + proposals[p]['content'][:12000]
                           + '\nThe other draft:\n' + proposals[other]['content'][:12000]
                           + '\nReview both drafts, point out errors and differences, and write an improved final answer.'
                           for p, other in (('claude', 'codex'), ('codex', 'claude'))}
                reviews = self._phase(cid, job, 'review', prompts)
            failures = [p for p, r in proposals.items() if not r['ok']]
            failures += [p + ' cross-review' for p, r in reviews.items() if not r['ok']]
            if failures:
                error = ', '.join(failures) + ' failed. Use only the answer that succeeded and check the failed connection.'
                summary = error + (' skipped the cross-review because the other draft is missing.' if not reviews else '')
            else:
                summary = 'Claude and Codex finished their separate analyses and cross-review. See each final answer above.'
            summary += '\nThe answers are saved as a separate output. Suggested commands were not run and no existing file was changed.'
            self._append(cid, self._message('system', summary, status='failed' if failures else 'succeeded', job_id=job))
        except Exception as exc:
            error = 'Something went wrong in the chat: ' + str(exc)[:500]
        finally:
            with self.lock:
                try:
                    item = self.snapshot(cid)
                    item.update(running=False, error=error)
                    for m in item['messages']:
                        if m['status'] == 'running':
                            m.update(status='failed', content=error or 'The work was interrupted.')
                    try:
                        item['artifact'] = self._artifact(item, job)
                    except Exception as exc:
                        item['artifact'] = None
                        item['error'] = (error + '\n' if error else '') + 'Could not save the output: ' + str(exc)[:300]
                    self._save(item)
                finally:
                    self.active.discard(cid)


service = ChatService()
