import assert from 'node:assert/strict'
import test from 'node:test'
import { calendar, readPlan } from '../static/enterprise_portal/product-post-calendar.js'

const entry = { id: 'a'.repeat(32), when: '2031-06-05T09:30', target: '官网', title: '缎带', copy: '样稿' }
const plan = { format: 'tradeloom-product-posts-v1', product: 'A-27', entries: [entry] }

test('local post plans round trip in calendar order without carrying approval', () => {
  const first = { ...entry, when: '2031-06-05T06:30', target: '商品平台', id: 'b'.repeat(32) }
  const original = readPlan({ ...plan, entries: [entry, first], checked: true })
  assert.deepEqual(original, { ...plan, entries: [first, entry] })
  assert.deepEqual(readPlan(JSON.parse(JSON.stringify(original))), original)
})

test('bad dates, incomplete copy, control characters, excess rows and duplicate IDs fail before replacement', () => {
  for (const bad of [{ target: '  ' }, { copy: '' }, { title: 'x\ny' }, { copy: '\0' },
    { when: '2030-02-29T10:00' }, { when: '2030-01-01T24:00' }, { when: '2030-03-01T00:00Z' }]) {
    assert.throws(() => readPlan({ ...plan, entries: [{ ...entry, ...bad }] }))
  }
  for (const entries of [[], [entry, entry], [null], Array.from({ length: 25 }, (_, n) => ({
    ...entry, id: n.toString(16).padStart(32, '0'),
  }))]) assert.throws(() => readPlan({ ...plan, entries }))
})

test('private ICS uses Beijing time, stable IDs, escaped text and UTF-8 octet folding', () => {
  const content = calendar(readPlan({ ...plan, entries: [{ ...entry, when: '2031-01-01T02:01',
    copy: '样稿🎀'.repeat(80) + '\r\nATTENDEE:blocked\\,;文字' }] }), new Date('2030-01-02T03:04:05Z'))
  assert.ok(content.endsWith('END:VCALENDAR\r\n'))
  for (const line of content.split('\r\n')) assert.ok(Buffer.byteLength(line) <= 75)
  const unfolded = content.replace(/\r\n /g, '')
  assert.ok(unfolded.includes('DTSTART:20301231T180100Z\r\n'))
  assert.ok(unfolded.includes('UID:' + entry.id + '@tradeloom.invalid\r\n'))
  assert.ok(unfolded.includes('CLASS:PRIVATE\r\n'))
  assert.ok(unfolded.includes('样稿🎀'.repeat(80) + '\\nATTENDEE:blocked\\\\\\,\\;文字'))
  assert.doesNotMatch(unfolded, /(?:^|\r\n)(?:ATTENDEE|ATTACH|METHOD|ORGANIZER|URL|BEGIN:VALARM)/)
})
