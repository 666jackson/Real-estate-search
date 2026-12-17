// 彩色序列色階（plasma 系：黃→橙→紅→洋紅→紫→靛），OKLab 明度單調遞減 0.88→0.40，
// 便宜＝亮、昂貴＝暗；色覺異常者仍可依明度排序，且每個標籤都有數字（顏色不是唯一線索）。
const RAMP=['#f6d746','#fca50a','#f0703a','#d4436d','#9c2a9b','#5a1aa0'];
const BREAKS=[1000,1500,2000,2500,3500];
const colorFor=w=>{let i=0;while(i<BREAKS.length&&w>=BREAKS[i])i++;return RAMP[i]};
