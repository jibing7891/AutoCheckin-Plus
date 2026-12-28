import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import ts from 'typescript'

const source = readFileSync(new URL('../src/checkinDisplay.ts', import.meta.url), 'utf8')
const js = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
}).outputText
const { isZiroSite } = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'))

test('the Ziro account form recognizes only its HTTPS root and console page', () => {
  for (const url of [
    'https://ziro.bot.cd', 'https://ziro.bot.cd/', 'https://ziro.bot.cd:443/console',
  ]) assert.equal(isZiroSite(url), true, url)
  for (const url of [
    'http://ziro.bot.cd', 'https://ziro.bot.cd/other', 'https://ziro.bot.cd/console?x=1',
    'https://ziro.bot.cd.evil.test', 'https://user@ziro.bot.cd',
  ]) assert.equal(isZiroSite(url), false, url)
})
