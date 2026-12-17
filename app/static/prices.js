const DARK=matchMedia('(prefers-color-scheme: dark)').matches;
// 單一色相、明度遞增的序列色階（已用 dataviz 驗證工具檢查：亮／暗模式皆通過）
const RAMP=DARK?['#1757ac','#2370cd','#338ced','#6aabf1','#9dc8f7','#cce3fd']:['#84b9f3','#519ced','#257de0','#1b64be','#0f4a96','#0b2f61'];
const BREAKS=[1000,1500,2000,2500,3500];
const colorFor=w=>{let i=0;while(i<BREAKS.length&&w>=BREAKS[i])i++;return RAMP[i]};
