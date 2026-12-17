'use strict';

// Local east/north metres around Taipei. Rounding all three cube coordinates
// together assigns a point to exactly one hexagon, also at a sloping edge.
const east = 100950, north = 110780, root3 = Math.sqrt(3);
function cellAt(x, y) {
  const q = x / root3 - y / 3, r = 2 * y / 3, s = -q - r;
  let a = Math.round(q), b = Math.round(r);
  const c = Math.round(s);
  const da = Math.abs(a-q), db = Math.abs(b-r), dc = Math.abs(c-s);
  if (da > db && da > dc) a = -b-c;
  else if (db > dc) b = -a-c;
  return [a,b];
}

// Approximation: weighted median of per-building medians, weighted by
// transaction count. The API does not return individual prices in these rows.
function aggregate(points, radius, prices) {
  const cells = new Map();
  for (let i=0; i<points.length; i+=5) {
    const [a,b] = cellAt((points[i+2]-121.5)*east/radius, (points[i+1]-25)*north/radius);
    const id = (a+10000)*20000 + b;
    let cell = cells.get(id);
    if (!cell) cells.set(id,cell={id,a,b,n:0,priced:0,values:[]});
    const count = points[i+3], price = prices ? prices.get(points[i]) : points[i+4];
    cell.n += count;
    if (Number.isFinite(price)) {
      cell.priced += count;
      cell.values.push([price,count]);
    }
  }
  const features = [];
  for (const {id,a,b,n,priced,values} of cells.values()) {
    const x = root3*(a+b/2), y = 1.5*b;
    const lng = 121.5+x*radius/east, lat = 25+y*radius/north;
    const ring = [];
    for (let j=0; j<6; j++) {
      const angle = (j+.5)*Math.PI/3;
      ring.push([lng+.93*radius*Math.cos(angle)/east,lat+.93*radius*Math.sin(angle)/north]);
    }
    ring.push(ring[0]);
    let m = null, cumulative = 0;
    for (const [price,count] of values.sort((u,v)=>u[0]-v[0])) {
      cumulative += count;
      if (2*cumulative >= priced) { m=price; break; }
    }
    features.push({type:'Feature',id,properties:{n,m,lng,lat,priced},
      geometry:{type:'Polygon',coordinates:[ring]}});
  }
  return {type:'FeatureCollection',features};
}

self.onmessage = async ({data:{points,radius,exQuery}}) => {
  try {
    // When the budget includes parking, keep the selected bids and weights.
    // Estimate their ex-parking prices without applying a gross budget to net prices.
    let prices;
    if (exQuery != null) {
      const res = await fetch('/api/buildings?'+exQuery);
      if (!res.ok) throw new Error();
      prices = new Map();
      for (const row of (await res.json()).rows) prices.set(row[0],row[4]);
    }
    self.postMessage(aggregate(points,radius,prices));
  } catch { self.postMessage(null); }
};
