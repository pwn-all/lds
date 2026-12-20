// Route views keyed by :id, stale responses ignored, queued job.cancel reloads the job.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { routeViewKey } from '../src/routeViewKey.ts'

const src = (rel) => readFileSync(new URL(`../src/${rel}`, import.meta.url), 'utf8')

test('routeViewKey is the :id string, otherwise unset', () => {
  assert.equal(routeViewKey({ id: 'prof-b' }), 'prof-b')
  assert.equal(routeViewKey({ id: '' }), undefined)
  assert.equal(routeViewKey({}), undefined)
  assert.equal(routeViewKey({ id: ['a', 'b'] }), undefined)
})

test('operator shells remount a view when its :id changes', () => {
  for (const file of ['views/AppShell.vue', 'views/devicelab/DeviceLabLayout.vue']) {
    const text = src(file)
    assert.match(text, /routeViewKey\(route\.params\)/)
    assert.match(text, /<component :is="Component" :key="routeViewKey\(route\.params\)"/)
  }
})

test('the profile editor remounts when the edited profile changes', () => {
  assert.match(src('views/ProfilesView.vue'), /:key="editorId \?\? `new:\$\{editorTemplate \?\? ''\}`"/)
})

test('the live view reconnects the screencast for the profile and page on screen', () => {
  const live = src('views/LiveView.vue')
  assert.match(live, /:key="`\$\{id\}:\$\{wanted \?\? 'auto'\}`"/)
  assert.match(live, /watch\(\(\) => props\.id/)
  const cast = src('views/live/Screencast.vue')
  assert.match(cast, /watch\(\(\) => \[props\.profileId, props\.path, props\.targetId\]/)
  assert.match(cast, /flush: 'post'/)
  assert.doesNotMatch(cast, /onMounted\(connect\)/)
})

test('diagnostics and session pages drop the previous id\'s report', () => {
  const diag = src('views/ProfileDiagnosticsView.vue')
  assert.match(diag, /report\.value = null/)
  assert.match(diag, /if \(asked !== props\.id\) return/)
  const session = src('views/devicelab/SessionReportView.vue')
  assert.match(session, /s\.value = null/)
  assert.match(session, /if \(asked !== props\.id\) return/)
  assert.match(session, /:key="s\.id"/)
})

test('device, network and check loads ignore a response for a previous selection', () => {
  assert.match(src('views/devicelab/DeviceDetailView.vue'), /if \(id !== selectedId\.value\) return/)
  assert.match(src('views/NetworkCenterView.vue'), /if \(id !== selectedId\.value\) return/)
  const panel = src('views/networks/NetworkTestPanel.vue')
  assert.match(panel, /if \(\(props\.network\?\.id \?\? null\) !== asked\) return/)
  assert.match(panel, /history\.value = \[\]/)
})

test('a queued job cancel reloads that job', () => {
  const jobs = src('stores/jobs.ts')
  assert.match(jobs, /e\.type === 'job\.cancel'/)
  assert.match(jobs, /fetchOne\(e\.id\)/)
})

test('the guide describes share links as view-only', () => {
  const guide = readFileSync(new URL('../../docs/GUIDE.md', import.meta.url), 'utf8')
  assert.match(guide, /view-only link for a set time/)
  assert.doesNotMatch(guide, /view-only or interactive link/)
})
