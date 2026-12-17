"use strict";

// 這個檔案只定義控制器。第一次按下「3D 城市」才載入 Cesium 和 widgets。
const CESIUM_BASE='https://cdn.jsdelivr.net/npm/cesium@1.127.0/Build/Cesium/';
let cesiumReady;
function loadCesium(){
  if(cesiumReady)return cesiumReady;
  window.CESIUM_BASE_URL=CESIUM_BASE;
  const script=document.createElement('script'),css=document.createElement('link');
  script.src=CESIUM_BASE+'Cesium.js';
  css.rel='stylesheet';
  css.href=CESIUM_BASE+'Widgets/widgets.css';
  cesiumReady=Promise.all([css,script].map(el=>new Promise((resolve,reject)=>{
    const timer=setTimeout(reject,18000);
    el.onload=()=>{clearTimeout(timer);resolve()};
    el.onerror=()=>{clearTimeout(timer);reject()};
    document.head.append(el);
  }))).catch(error=>{
    script.remove();css.remove();cesiumReady=null;
    throw error;
  });
  return cesiumReady;
}

// EPSG:3826，單位為公尺。40 m 小於格寬，只需查本格和周圍八格。
// NLSC volumes carry TWD97 TM2 centroids (CENT_E_97/N_97); inverse of app/twd97.py (round trip < 1 mm).
function twd97ToLngLat(x,y){
  const a=6378137,b=6356752.314245,lon0=121*Math.PI/180,k0=0.9999,e=Math.sqrt(1-b*b/(a*a)),e2=e*e/(1-e*e);
  x-=250000;
  const mu=y/k0/(a*(1-e**2/4-3*e**4/64-5*e**6/256)),e1=(1-Math.sqrt(1-e*e))/(1+Math.sqrt(1-e*e));
  const fp=mu+(3*e1/2-27*e1**3/32)*Math.sin(2*mu)+(21*e1**2/16-55*e1**4/32)*Math.sin(4*mu)+(151*e1**3/96)*Math.sin(6*mu)+(1097*e1**4/512)*Math.sin(8*mu);
  const s=Math.sin(fp),c=Math.cos(fp),t=Math.tan(fp),C1=e2*c*c,T1=t*t,w=1-e*e*s*s;
  const R1=a*(1-e*e)/Math.pow(w,1.5),N1=a/Math.sqrt(w),D=x/(N1*k0);
  const lat=fp-(N1*t/R1)*(D*D/2-(5+3*T1+10*C1-4*C1*C1-9*e2)*D**4/24+(61+90*T1+298*C1+45*T1*T1-3*C1*C1-252*e2)*D**6/720);
  const lon=lon0+(D-(1+2*T1+C1)*D**3/6+(5-2*C1+28*T1-3*C1*C1+8*e2+24*T1*T1)*D**5/120)/c;
  return [lon*180/Math.PI,lat*180/Math.PI];
}

function priceGrid(rows){
  const cells=new Map(),key=(x,y)=>x*1000000+y;
  for(const row of rows){
    const k=key(Math.floor(row[1]/50),Math.floor(row[2]/50));
    if(!cells.has(k))cells.set(k,[]);
    cells.get(k).push(row);
  }
  return (e,n)=>{
    if(!Number.isFinite(e)||!Number.isFinite(n))return null;
    const x=Math.floor(e/50),y=Math.floor(n/50);
    let best=null,distance=40*40;
    for(let i=x-1;i<=x+1;i++)for(let j=y-1;j<=y+1;j++){
      const bucket=cells.get(key(i,j));
      if(!bucket)continue;
      for(const row of bucket){
        const d=(e-row[1])**2+(n-row[2])**2;
        if(d<distance||(d===distance&&(!best||row[0]<best[0]))){
          distance=d;best=row;
        }
      }
    }
    return best;
  };
}

class CityView {
  constructor(center,zoom){
    this.target=center;
    this.height=Math.max(320,Math.min(1150,950*2**(15-zoom)));
    this.google=CONFIG.google_3d_enabled===true&&!!CONFIG.map_tiles_key;
    this.tiles=new Map();
    this.pendingRoots=new Set();
    this.features=new WeakMap();
    this.heights=new Map();
    this.total=0;
    this.matched=0;
    this.closed=false;
  }

  toast(text){
    let t=$('city-toast');
    if(!t){t=document.createElement('div');t.id='city-toast';t.setAttribute('role','status');$('city').parentElement.append(t)}
    t.textContent=text;t.hidden=false;
    clearTimeout(this.toastTimer);this.toastTimer=setTimeout(()=>{t.hidden=true},3600);
  }

  orbitNote(){
    return reduceMotion.matches
      ?'系統已開啟「減少動態效果」，所以只移到建物旁、不自動環繞（Windows：設定 → 協助工具 → 視覺效果 → 動畫效果）'
      :'拖曳、滾輪或按 Esc 停止環繞';
  }

  message(text,failed=false){
    if(this.closed)return;
    $('city-state').hidden=!text;
    $('city-message').textContent=text;
    $('city-actions').hidden=!failed;
  }

  async start(){
    this.message('正在載入 3D 城市…');
    let failure='無法載入 3D 檢視器，請檢查網路連線。';
    this.timeout=setTimeout(()=>this.fail(failure),25000);
    try{
      await loadCesium();
      if(this.closed)return;
      failure='無法啟動 3D，請確認瀏覽器支援 WebGL 2。';
      const imagery=this.google?null:new Cesium.UrlTemplateImageryProvider({url:EMAP,maximumLevel:19});
      const viewer=this.viewer=new Cesium.Viewer('city',{
        baseLayer:imagery?new Cesium.ImageryLayer(imagery):false,
        terrainProvider:new Cesium.EllipsoidTerrainProvider(),
        baseLayerPicker:false,geocoder:false,sceneModePicker:false,navigationHelpButton:false,
        timeline:false,animation:false,infoBox:false,selectionIndicator:false,
        homeButton:false,fullscreenButton:false,scene3DOnly:true,showRenderLoopErrors:false,
        requestRenderMode:true,maximumRenderTimeChange:Infinity,
        creditContainer:$('city-credits'),showCreditsOnScreen:true
      });
      viewer.scene.globe.preloadAncestors=false;
      viewer.scene.globe.preloadSiblings=false;
      viewer.scene.screenSpaceCameraController.minimumZoomDistance=40;
      if(this.google)viewer.scene.screenSpaceCameraController.enableCollisionDetection=false;
      viewer.scene.postRender.addEventListener(()=>{if(!this.orbit?.running)placeLabels()});
      viewer.scene.renderError.addEventListener(()=>queueMicrotask(()=>this.fail('3D 畫面中斷，請重試。')));
      imagery?.errorEvent.addEventListener(()=>this.message('國土測繪中心底圖部分載入失敗。',true));
      this.neutral=Cesium.Color.fromCssColorString('#d7dce2').withAlpha(this.google ? .18 : .55);
      this.colors=new Map(RAMP.map(c=>[c,Cesium.Color.fromCssColorString(c).withAlpha(this.google ? .52 : 1)]));
      this.bindInput();
      this.fly(this.target,true);

      failure='國土測繪中心三維建物服務未回應。';
      this.message('正在載入雙北三維建物…');
      clearTimeout(this.timeout);
      this.timeout=setTimeout(()=>this.fail(failure),25000);
      const jobs=[
        this.addTiles('https://3dtiles.nlsc.gov.tw/building/tiles3d/30/tileset.json'),
        this.addTiles('https://3dtiles.nlsc.gov.tw/building/tiles3d/35/tileset.json')
      ];
      if(this.google){
        const url='https://tile.googleapis.com/v1/3dtiles/root.json?key='+encodeURIComponent(CONFIG.map_tiles_key);
        jobs.push(this.addTiles(url,true).then(t=>{this.googleTiles=t;return t}).catch(()=>this.dropGoogle()));
      }
      const [taipei,newTaipei]=await Promise.all(jobs);
      if(this.closed)return;
      // 視野外的城市可能沒有任何請求，不能只等待兩市的 tileLoad。
      const stop=viewer.scene.postRender.addEventListener(()=>{
        if(!this.total&&!(taipei.tilesLoaded&&newTaipei.tilesLoaded))return;
        stop();
        clearTimeout(this.timeout);
        if($('city-actions').hidden)this.message('');
      });
      viewer.scene.requestRender();
    }catch{this.fail(failure)}
  }

  async addTiles(url,google=false){
    const request=new Cesium.Request();
    this.pendingRoots.add(request);
    const options={url,request};
    if(google){
      const logo=Cesium.GoogleMaps?.getDefaultCredit?.()??
        new Cesium.Credit(`<img src="${CESIUM_BASE}Assets/Images/google_credits.png" alt="Google">`,true);
      options.credits=[logo];
    }
    const resource=new Cesium.Resource(options);
    const tileset=await Cesium.Cesium3DTileset.fromUrl(resource,{
      maximumScreenSpaceError:google?16:12,
      preloadWhenHidden:false,preloadFlightDestinations:false,showCreditsOnScreen:true
    });
    this.pendingRoots.delete(request);
    if(this.closed){tileset.destroy();return}
    tileset.tileFailed.addEventListener(()=>{
      this.message(google?'部分 Google 3D 圖磚載入失敗。':'國土測繪中心部分三維建物載入失敗。',true);
    });
    // Google 圖磚保留原貌，只有國土測繪中心量體會進入比對與上色流程。
    if(!google){
      tileset.colorBlendMode=Cesium.Cesium3DTileColorBlendMode.REPLACE;
      tileset.tileLoad.addEventListener(tile=>this.loadTile(tile));
      tileset.tileUnload.addEventListener(tile=>this.unloadTile(tile));
    }
    this.viewer.scene.primitives.add(tileset);
    this.viewer.scene.requestRender();
    return tileset;
  }

  loadTile(tile){
    if(this.closed)return;
    const entries=[];
    const read=content=>{
      if(content.innerContents?.length){content.innerContents.forEach(read);return}
      for(let i=0;i<content.featuresLength;i++){
        const feature=content.getFeature(i);
        const e=feature.getProperty('CENT_E_97'),n=feature.getProperty('CENT_N_97');
        const item={feature,e:e==null?NaN:Number(e),n:n==null?NaN:Number(n)};
        entries.push(item);
        this.features.set(feature,item);
      }
    };
    read(tile.content);
    if(!entries.length)return;
    this.tiles.set(tile,entries);
    this.total+=entries.length;
    this.paint(entries);
    this.report();
  }

  unloadTile(tile){
    const entries=this.tiles.get(tile);
    if(!entries)return;
    for(const item of entries){
      if(item===this.hover)this.clearHover();
      if(item.row)this.matched--;
      this.features.delete(item.feature);
    }
    this.total-=entries.length;
    this.tiles.delete(tile);
    this.report();
  }

  paint(entries){
    for(const item of entries){
      item.row=this.nearest?.(item.e,item.n);
      if(item.row)this.matched++;
      if(item.row){ // tallest matched NLSC volume per building, so its price label sits on the roof
        const h=Number(item.feature.getProperty('BUILD_H'));
        if(h>(this.heights.get(item.row[0])||0))this.heights.set(item.row[0],h);
      }
      item.color=item.row?this.colors.get(colorFor(item.row[4])):this.neutral;
      item.feature.color=item.color;
    }
  }

  setRows(rows){
    if(this.closed)return;
    this.updating=false;
    this.clearHover();
    this.nearest=priceGrid(rows);
    this.heights.clear();
    this.matched=0;
    this.viewer.scene.screenSpaceCameraController.enableCollisionDetection=true;
    this.matched=0;
    for(const entries of this.tiles.values())this.paint(entries);
    this.viewer?.scene.requestRender();
    this.report();
  }

  report(){
    clearTimeout(this.logTimer);
    if(!this.closed&&this.nearest&&this.total){
      this.logTimer=setTimeout(()=>console.log(`[3d] matched ${this.matched} / ${this.total} features`),500);
    }
  }

  center(){
    if(!this.viewer||this.closed)return this.target;
    const {camera,canvas}=this.viewer;
    const p=camera.pickEllipsoid(new Cesium.Cartesian2(canvas.clientWidth/2,canvas.clientHeight/2));
    if(!p)return this.target;
    const c=Cesium.Cartographic.fromCartesian(p);
    return [Cesium.Math.toDegrees(c.longitude),Cesium.Math.toDegrees(c.latitude)];
  }

  // Resolve an explicit click only. A later API/filter refresh may replace
  // the sheet, but must never restart an interrupted camera.
  prepareOrbit(bid){
    this.endOrbit();
    if(!this.viewer||this.closed||document.hidden)return;
    this.pendingBid=bid;
    this.viewer.camera.cancelFlight();
  }

  focusBuilding(b){
    if(this.pendingBid!==b.bid||this.closed||!this.viewer||document.hidden)return;
    this.pendingBid=null;
    if(!Number.isFinite(b.lng)||!Number.isFinite(b.lat))return;
    this.orbitAt(b.lng,b.lat,this.heights.get(b.bid)||Math.max(0,Number(b.total_floors)||0)*3);
  }

  // Only our data (DB position, or the NLSC centroid) and NLSC BUILD_H / DB floors define this ENU frame.
  // No terrain/photogrammetry queries, even for the initial flight.
  orbitAt(lng,lat,h){
    const b={lng,lat};
    const origin=Cesium.Cartesian3.fromDegrees(lng,lat,h*.5);
    this.orbit={
      frame:Cesium.Transforms.eastNorthUpToFixedFrame(origin),
      heading:this.viewer.camera.heading,pitch:Cesium.Math.toRadians(-25),
      range:Math.min(400,Math.max(150,h*3.4)),running:false
    };
    this.target=[b.lng,b.lat];
    if(reduceMotion.matches){
      this.viewer.camera.setView(this.orbitView());
      this.viewer.scene.requestRender();
    }else if(!stage.classList.contains('sv-on'))this.resumeOrbit();
  }

  orbitView(){
    const {frame,heading,pitch,range}=this.orbit;
    const horizontal=range*Math.cos(pitch);
    const local=new Cesium.Cartesian3(-Math.sin(heading)*horizontal,-Math.cos(heading)*horizontal,-range*Math.sin(pitch));
    return {
      destination:Cesium.Matrix4.multiplyByPoint(frame,local,new Cesium.Cartesian3()),
      orientation:{heading,pitch,roll:0}
    };
  }

  orbitControl(){
    const button=$('orbit');
    if(!button)return;
    button.hidden=!this.orbit||reduceMotion.matches||stage.classList.contains('sv-on');
    button.textContent=this.orbit?.running?'暫停環繞':'繼續環繞';
    button.onclick=()=>this.orbit?.running?this.pauseOrbit():this.resumeOrbit();
  }

  resumeOrbit(){
    const o=this.orbit;
    if(!o||o.running||this.closed||document.hidden||reduceMotion.matches)return;
    this.clearHover();
    const {camera,scene}=this.viewer;
    o.running=true;
    this.orbitControl();
    $('labels').hidden=true;
    const start=performance.now();
    this.orbitTimer=setTimeout(()=>this.pauseOrbit(),120000);
    let last=0;
    const tick=now=>{
      if(!o.running||o!==this.orbit)return;
      if(document.hidden||reduceMotion.matches||now-start>=120000){this.pauseOrbit();return}
      if(last)o.heading+=Cesium.Math.toRadians(8)*Math.min(.1,(now-last)/1000);
      last=now;
      camera.setView(this.orbitView());
      scene.requestRender();
      this.orbitFrame=requestAnimationFrame(tick);
    };
    camera.flyTo({...this.orbitView(),duration:1.6,easingFunction:Cesium.EasingFunction.CUBIC_IN_OUT,
      complete:()=>{if(o.running)this.orbitFrame=requestAnimationFrame(tick)},
      cancel:()=>{if(o.running)this.pauseOrbit()}});
  }

  pauseOrbit(){
    this.pendingBid=null;
    if(!this.orbit?.running)return false;
    this.orbit.running=false;
    clearTimeout(this.orbitTimer);
    cancelAnimationFrame(this.orbitFrame);
    this.viewer.camera.cancelFlight();
    $('labels').hidden=false;
    this.orbitControl();
    declutter();
    return true;
  }

  endOrbit(){
    this.pauseOrbit();
    this.orbit=null;
    this.orbitControl();
  }

  fly(center,initial=false){
    this.endOrbit();
    this.target=center;
    if(!this.viewer||this.closed)return;
    const {camera}=this.viewer;
    this.clearHover();
    camera.cancelFlight();
    const frame=Cesium.Transforms.eastNorthUpToFixedFrame(Cesium.Cartesian3.fromDegrees(...center));
    // 沿目標的地方北向後退一個高度，使俯角 45° 時中心仍對準原街廓。
    const view=h=>({
      destination:Cesium.Matrix4.multiplyByPoint(frame,new Cesium.Cartesian3(0,-h,h),new Cesium.Cartesian3()),
      orientation:{heading:0,pitch:Cesium.Math.toRadians(-45),roll:0}
    });
    if(reduceMotion.matches)camera.setView(view(this.height));
    else{
      if(initial)camera.setView(view(this.height*1.65));
      camera.flyTo({...view(this.height),duration:.85});
    }
  }

  // Screen position of a point (lng, lat, metres above ground) inside the 3D canvas, or null if off-screen/behind.
  project(lng,lat,h){
    if(!this.viewer||this.closed)return null;
    const scene=this.viewer.scene,T=Cesium.SceneTransforms;
    const world=Cesium.Cartesian3.fromDegrees(lng,lat,h);
    const cam=scene.camera;
    const toPoint=Cesium.Cartesian3.subtract(world,cam.positionWC,new Cesium.Cartesian3());
    if(Cesium.Cartesian3.dot(toPoint,cam.directionWC)<=0)return null;
    return (T.worldToWindowCoordinates||T.wgs84ToWindowCoordinates)(scene,world)??null;
  }

  heightOf(bid){return (this.heights.get(bid)||30)+4}

  // Fly so the whole [w,s,e,n] box is in view at the usual 45° pitch.
  flyBox(b){
    const span=Math.max((b[2]-b[0])*101000,(b[3]-b[1])*111000);
    this.height=Math.max(260,Math.min(9000,span*.95));
    this.fly([(b[0]+b[2])/2,(b[1]+b[3])/2]);
  }

  zoom(direction){
    this.pauseOrbit();
    if(!this.viewer||this.closed)return;
    const camera=this.viewer.camera;
    camera.cancelFlight();
    const amount=camera.positionCartographic.height;
    if(direction>0)camera.zoomIn(amount*.42);
    else camera.zoomOut(amount*.6);
    this.viewer.scene.requestRender();
  }

  clearHover(){
    if(!this.hover)return;
    this.hover.feature.color=this.hover.color;
    this.hover=null;
    $('tip').hidden=true;
    this.viewer.canvas.style.cursor='';
    this.viewer.scene.requestRender();
  }

  bindInput(){
    const {canvas,scene,camera,screenSpaceEventHandler:handler}=this.viewer;
    this.inputEvents=new AbortController();
    const options={passive:true,signal:this.inputEvents.signal};
    const stop=()=>this.pauseOrbit();
    canvas.addEventListener('pointerdown',stop,options);
    canvas.addEventListener('wheel',stop,options);
    document.addEventListener('visibilitychange',()=>{if(document.hidden)stop()},options);
    reduceMotion.addEventListener('change',()=>{stop();this.orbitControl()},options);
    // Identify which of *our* NLSC volumes is under the cursor. The Google tileset is left out of this
    // one pick pass (show=false only while scene.pick runs; nothing is drawn differently on screen), so the
    // Google mesh never swallows the click. Nothing is read or measured from the Google tiles.
    const pick=pos=>{
      if(this.updating)return null;
      const g=this.googleTiles,was=g?.show;
      if(g)g.show=false;
      try{return this.features.get(scene.pick(pos))||null}
      finally{if(g)g.show=was}
    };
    const select=pos=>{
      const item=pick(pos);
      if(item?.row){this.clearHover();this.toast('前往並環繞這棟建物・'+this.orbitNote());openSheet(item.row[0]);return}
      if(!item)return;
      const [lng,lat]=twd97ToLngLat(item.e,item.n);
      if(!Number.isFinite(lng)||!Number.isFinite(lat))return;
      this.clearHover();
      if(selected!=null)closeSheet();
      this.endOrbit();
      this.orbitAt(lng,lat,Number(item.feature.getProperty('BUILD_H'))||30);
      this.orbitControl();
      this.toast('這棟沒有符合目前條件的成交，環繞觀看・'+this.orbitNote());
    };
    const types=Cesium.ScreenSpaceEventType;
    handler.removeInputAction(types.LEFT_DOUBLE_CLICK);
    handler.setInputAction(e=>select(e.position),types.LEFT_CLICK);
    handler.setInputAction(e=>{
      if(this.pendingFrame||this.moving)return;
      const pos=Cesium.Cartesian2.clone(e.endPosition);
      this.pendingFrame=requestAnimationFrame(()=>{
        this.pendingFrame=0;
        if(this.moving)return;
        const item=pick(pos);
        if(item!==this.hover)this.clearHover();
        if(!item)return;
        const tip=$('tip');
        if(!this.hover){
          this.hover=item;
          item.feature.color=Cesium.Color.lerp(item.color,Cesium.Color.WHITE,.32,new Cesium.Color()).withAlpha(Math.max(item.color.alpha,.6));
          scene.requestRender();
          canvas.style.cursor='pointer';
          const floors=Number(item.feature.getProperty('BUILD_H'))>0?`約 ${Math.round(Number(item.feature.getProperty('BUILD_H')))} 公尺高 · `:'';
          tip.innerHTML=item.row?`<span>${F.include_parking?'含車位':'扣除車位'}總價中位數</span>
            <div><b>${fmt(item.row[4])}</b> 萬 · ${fmt(item.row[3])} 筆</div><span>鄰近成交建物 · 點選看明細並環繞</span>`
            :`<span>這棟沒有符合目前條件的成交</span><div>${floors}國土測繪中心建物</div><span>點選環繞觀看</span>`;
          tip.hidden=false;
        }
        const w=tip.offsetWidth,h=tip.offsetHeight;
        tip.style.left=Math.max(4,pos.x+w+16<canvas.clientWidth?pos.x+14:pos.x-w-14)+'px';
        tip.style.top=Math.max(4,Math.min(pos.y-h/2,canvas.clientHeight-h-4))+'px';
      });
    },types.MOUSE_MOVE);
    camera.moveStart.addEventListener(()=>{this.moving=true;backgroundFilm.setMoving(true);this.clearHover()});
    camera.moveEnd.addEventListener(()=>{this.moving=false;backgroundFilm.setMoving(false);declutter()});
    canvas.onpointerleave=()=>{
      cancelAnimationFrame(this.pendingFrame);
      this.pendingFrame=0;
      this.clearHover();
    };
    canvas.tabIndex=0;
    canvas.setAttribute('aria-label','3D 城市，方向鍵移動，Enter 開啟畫面中央建物明細');
    canvas.onkeydown=e=>{
      const move={ArrowLeft:'moveLeft',ArrowRight:'moveRight',ArrowUp:'moveUp',ArrowDown:'moveDown'}[e.key];
      if(move)this.pauseOrbit();
      if(move)camera[move](camera.positionCartographic.height*.12);
      else if(e.key==='Enter')select(new Cesium.Cartesian2(canvas.clientWidth/2,canvas.clientHeight/2));
      else return;
      e.preventDefault();
      scene.requestRender();
    };
  }

  // Google 3D unavailable (daily quota reached = HTTP 429, key/network error): keep the city usable with the
  // NLSC buildings on the NLSC basemap instead of failing the whole 3D view.
  dropGoogle(){
    if(this.closed||!this.viewer)return;
    this.google=false;this.googleTiles=null;
    document.body.classList.remove('google-city');
    this.viewer.imageryLayers.addImageryProvider(new Cesium.UrlTemplateImageryProvider({url:EMAP,maximumLevel:19}));
    this.neutral=Cesium.Color.fromCssColorString('#d7dce2').withAlpha(.55);
    this.colors=new Map(RAMP.map(c=>[c,Cesium.Color.fromCssColorString(c)]));
    for(const entries of this.tiles.values())this.paint(entries);
    this.toast('Google 3D 今天暫時無法使用（可能已達每日免費額度），改用國土測繪中心 3D 建物。');
    this.viewer.scene.requestRender();
  }

  fail(message){
    if(this.closed)return;
    this.message(message,true);
    this.destroy();
  }

  destroy(){
    this.inputEvents?.abort();
    this.endOrbit();
    if(this.moving)backgroundFilm.setMoving(false);
    this.closed=true;
    clearTimeout(this.timeout);clearTimeout(this.logTimer);
    cancelAnimationFrame(this.pendingFrame);
    $('tip').hidden=true;
    for(const request of this.pendingRoots)request.cancel();
    this.pendingRoots.clear();
    this.tiles.clear();
    this.hover=null;
    this.nearest=null;
    this.viewer?.destroy();
    this.viewer=null;
    $('city').replaceChildren();
    $('city-credits').replaceChildren();
  }
}
