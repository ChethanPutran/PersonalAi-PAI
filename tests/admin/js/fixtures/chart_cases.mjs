// Shared chart inputs for the HUD snapshot (kept identical in the test).
export const CASES = {
  stacked: { labels: ['Mon','Tue','Wed','Thu','Fri','Sat','Sun','Mon','Tue','Wed'], titles: null, series: [{ name: 'Prompt', values: [10,200,30,0,55,70,1200,3,4,5], cls: 'ch-s0' }, { name: 'Completion', values: [5,20,3,0,15,7,300,1,1,0], cls: 'ch-s1' }], fmt: (v) => `${v}t`, ariaLabel: 'Tokens' },
  grouped: { labels: ['a','b','c'], series: [{ name: 'X', values: [1,2,3] }, { name: 'Y', values: [3,2,1] }], stacked: false, width: 360, height: 150 },
  empty: { labels: [], series: [] },
  line: { labels: ['1','2','3','4','5'], titles: ['c1','c2','c3','c4','c5'], series: [{ name: 'Cost', values: [0.1,0.4,0.2,0.9,0.3], cls: 'ch-s3' }, { name: 'Total', values: [0.1,0.5,0.7,1.6,1.9], cls: 'ch-s2' }], width: 360, height: 150, fmt: (v) => `$${v}` },
  line1: { labels: ['only'], series: [{ name: 'A', values: [5] }] },
};
