import test from 'node:test'
import assert from 'node:assert/strict'
import { parseEpisodeBodies, buildOutlineDirectory, mergeDirectoryEpisodeBodies, isSubstantialEpisodeBody } from '../src/pages/drama/dramaWorkspaceUtils.ts'

test('planned first episode and sparse legacy numbers keep their identities', () => {
  const draft = buildOutlineDirectory(parseEpisodeBodies(null), 1)
  assert.equal(draft[0].episodeNumber, 1)
  const episodes = [{ content: 'legacy' }, { episodeNumber: '3', body: 'x'.repeat(500) }]
  for (const episode_content of [episodes, { episodes }]) {
    const rows = parseEpisodeBodies({ episode_content })
    const merged = mergeDirectoryEpisodeBodies(buildOutlineDirectory(rows, 1), rows)
    assert.deepEqual(merged.map(row => row.body), ['legacy', '', episodes[1].body])
    assert.equal(isSubstantialEpisodeBody(merged[2].body), true)
    assert.equal(isSubstantialEpisodeBody('x'.repeat(499) + ' '), false)
  }
})

test('ambiguous episode numbers cannot enter the editor', () => {
  for (const episode_content of [[{}, { episodeNumber: '1' }], [{ episodeNumber: true }], [null], { episodes: 1 }]) {
    assert.throws(() => parseEpisodeBodies({ episode_content }))
  }
})
