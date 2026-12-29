// 不花钱的自查：固定脚本代替模型
import { RunStore } from '../packages/homunculus/src/runners/runs.ts';
import { loadProjectGoals } from '../packages/homunculus/src/goals-run.ts';
import { writeFile } from 'node:fs/promises';
const [goalId, out] = process.argv.slice(2);
const store = new RunStore(process.cwd(), out!);
const p = (await loadProjectGoals('../../trial')).find((x) => x.goals.some((g) => g.id === goalId))!;
const goal = p.goals.find((g) => g.id === goalId)!;
const run = await store.startPersonaRun({ task: { ...goal, startUrl: `http://127.0.0.1:5191${goal.startUrl}` }, ability: 'typical-phone', archetype: p.file, seed: 'dry' });
let shown = store.begin(run.id);
const img = store.imagesFor(run.id); console.log('首屏图片', img.length); 
const find = (re: RegExp) => { const m = [...shown.matchAll(/\[(\d+)\] ([^\n]*)/g)].reverse().find((x) => re.test(x[2]!)); return m ? Number(m[1]) : undefined; };
const act = async (type: any, target?: number, text?: string, expectSee: string[] = []) => {
  shown = await store.act(run.id, { reaction: '', expectationMet: 'n/a', remark: '', action: { type, ...(target ? { target } : {}), ...(text ? { text } : {}) }, expectation: '', expectSee, confidence: 1 } as any);
  const im = store.imagesFor(run.id);
  if (im[0]) await writeFile(`${out}/dry-img.png`, Buffer.from(im[0], 'base64'));
  const t = (store as any).live.get(run.id)?.run.turns.at(-1);
  console.log(`\n### ${type} ${target ?? ''} ${text ?? ''} => ${t?.resolved} | 耐心 ${t?.patience} | ${JSON.stringify(t?.damage.map((d: any) => [d.event, d.points, d.detail]))}\n${shown.slice(0, 1500)}`);
};
console.log(shown.slice(-900));
await act('look', undefined, 'bottom');
await act('click', find(/text field/), undefined, ['keyboard']);
await act('type', find(/text field/), goalId.endsWith('zh') ? '小石' : 'Rowan');
await act('press', undefined, 'done');
await act('scroll', undefined, 'down');
await act('click', find(/filled red/));
await act('look', undefined, 'middle');
for (let i = 0; i < 8 && !(store.get(run.id).status === 'done'); i++) {
  const c = find(/Challenge|挑战|Day 2|第 2 天/);
  await act(c ? 'click' : 'wait', c);
}
await store.cancel(run.id); await store.close();
