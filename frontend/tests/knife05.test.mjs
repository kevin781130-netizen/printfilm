import {test} from 'node:test'
import assert from 'node:assert/strict'
import {pickAudio,pickVideo} from '../src/features/printfilm-studio/mediaAutoSelect.ts'

test('audio prefers a routed default',()=> {
  assert.equal(pickAudio(['a','b'],'b'),'b')
  assert.equal(pickAudio(['a'],'b'),'a')
  assert.throws(()=>pickAudio([],'b'))
})
test('video compares valid unique quotes',async()=>{
  const calls=[]
  const id=await pickVideo(['a','b','c','c','d'], async id=>{
    calls.push(id)
    if(id==='b') throw Error()
    return {a:10,c:2,d:-1}[id]
  },()=>true)
  assert.equal(id,'c')
  assert.equal(calls.length,4)
})
test('reject stale or absent quotes',async()=>{
  await assert.rejects(pickVideo(['a'],async()=>1,()=>false))
  await assert.rejects(pickVideo(['a'],async()=>NaN,()=>true))
})
