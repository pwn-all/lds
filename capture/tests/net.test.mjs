import assert from 'node:assert/strict'
import { test } from 'node:test'
import { detectMode } from '../src/app/mode.ts'
import { stun } from '../src/app/net.ts'

const url = 'stun:capture.example:3479'

test('ICE uses the STUN host and port advertised in server mode', async () => {
  const mode = detectMode({ querySelector: () => ({ content: JSON.stringify({ stun: url }) }) })
  let config
  globalThis.RTCPeerConnection = class {
    constructor(options) { config = options }
    createDataChannel() {}
    async createOffer() { return {} }
    async setLocalDescription() {
      this.onicecandidate({ candidate: { candidate: 'candidate:1 1 UDP 1 192.0.2.1 1234 typ srflx' } })
      this.onicecandidate({ candidate: null })
    }
    close() {}
  }
  const result = await stun(mode.server.stun, 50)
  assert.deepEqual(config, { iceServers: [{ urls: url }] })
  assert.deepEqual(result, { server: url, public: ['192.0.2.1'], types: ['srflx'], error: '' })
})

test('a refused peer connection returns a STUN result with the error', async () => {
  globalThis.RTCPeerConnection = class {
    constructor() { throw new DOMException('connection refused', 'NotAllowedError') }
  }
  assert.deepEqual(await stun(url), { server: url, public: [], types: [], error: 'connection refused' })
})

test('the STUN deadline covers a pending offer and closes the connection', { timeout: 1000 }, async () => {
  let closed = false
  globalThis.RTCPeerConnection = class {
    createDataChannel() {}
    createOffer() { return new Promise(() => {}) }
    close() { closed = true }
  }
  const result = await stun(url, 20)
  assert.equal(closed, true)
  assert.match(result.error, /no answer/)
})

test('an empty ICE candidate finishes gathering before the deadline without adding a type', { timeout: 1000 }, async () => {
  globalThis.RTCPeerConnection = class {
    createDataChannel() {}
    async createOffer() { return {} }
    async setLocalDescription() {
      this.onicecandidate({ candidate: { candidate: 'candidate:1 1 UDP 1 192.0.2.1 1234 typ srflx' } })
      this.onicecandidate({ candidate: { candidate: '' } })
    }
    close() {}
  }
  assert.deepEqual(await stun(url), { server: url, public: ['192.0.2.1'], types: ['srflx'], error: '' })
})
