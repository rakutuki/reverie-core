/* Reverie Zero-CDN WebGL2 VRM 0.x / 1.0 Lite Renderer (v0.13.0) */
(function(G){
"use strict";
const VERSION="0.13.0",GLB_MAGIC=0x46546C67,CHUNK_JSON=0x4E4F534A,CHUNK_BIN=0x004E4942;
const CI={5120:[Int8Array,1,"getInt8",127],5121:[Uint8Array,1,"getUint8",255],5122:[Int16Array,2,"getInt16",32767],5123:[Uint16Array,2,"getUint16",65535],5125:[Uint32Array,4,"getUint32",4294967295],5126:[Float32Array,4,"getFloat32",1]};
const TC={SCALAR:1,VEC2:2,VEC3:3,VEC4:4,MAT2:4,MAT3:9,MAT4:16};
const F32=a=>new Float32Array(a),clamp=(v,a,b)=>v<a?a:v>b?b:v,isN=x=>typeof x==="number",isA=Array.isArray,isU=n=>isN(n)&&Number.isSafeInteger(n)&&n>=0,HY=Math.hypot,AB=Math.abs,MX=Math.max,SQ=Math.sqrt,SN=Math.sin,CS=Math.cos,EX=Math.exp;
const MAX_ACC_ELEMS=16777216,MAX_ACC_BYTES=67108864,MAX_NODES=65536,MAX_SKIN_JOINTS=1024;
const rng=m=>{throw new RangeError(m);},pg=m=>rng("parseGlb: "+m),ra=m=>rng("readAccessor: "+m);

function parseGlb(buf){
if(!(buf instanceof ArrayBuffer))throw new TypeError("parseGlb: ArrayBuffer");
const bl=buf.byteLength;if(bl<20)pg("short "+bl);
const dv=new DataView(buf),mg=dv.getUint32(0,true);if(mg!==GLB_MAGIC)pg("magic 0x"+mg.toString(16));
const ver=dv.getUint32(4,true);if(ver!==2)pg("ver "+ver);
const tot=dv.getUint32(8,true);if(tot<20||tot>bl)pg("len OOB");
let off=12;if(off+8>tot)pg("no JSON");
const jL=dv.getUint32(off,true),jT=dv.getUint32(off+4,true);off+=8;
if(jT!==CHUNK_JSON||off+jL>tot)pg("JSON OOB");
const jb=new Uint8Array(buf,off,jL),jt=typeof TextDecoder!=="undefined"?new TextDecoder("utf-8").decode(jb):String.fromCharCode.apply(null,jb);
const gltf=JSON.parse(jt.replace(/\0+$/,""));if(!gltf||typeof gltf!=="object")pg("bad JSON");
off+=jL;let bin=null;
while(off<tot){
if(off+8>tot)pg("trunc chunk");
const cL=dv.getUint32(off,true),cT=dv.getUint32(off+4,true);off+=8;
if(off+cL>tot)pg("chunk OOB");
if(cT===CHUNK_BIN&&bin===null)bin=new Uint8Array(buf,off,cL);
off+=cL;
}
return{gltf,json:gltf,bin:bin||new Uint8Array(0),version:ver,totalLength:tot};
}

function toU8(b){
if(b instanceof Uint8Array)return b;if(b instanceof ArrayBuffer)return new Uint8Array(b);
if(ArrayBuffer.isView(b))return new Uint8Array(b.buffer,b.byteOffset,b.byteLength);ra("bad bin");
}
function chkBv(g,blen,i){
const bvs=g&&g.bufferViews;if(!isA(bvs)||!isU(i)||i>=bvs.length)ra("bv OOB");
const bv=bvs[i];if(!bv||typeof bv!=="object")ra("bad bv");
const bo=bv.byteOffset??0,bl=bv.byteLength;
if(!isU(bo)||!isU(bl)||bo+bl>blen)ra("bv range");return{bv,bo,bl};
}
function rdEl(dv,base,cnt,cc,st,ci,out){
const fn=ci[2],sz=ci[1],le=sz>1;
for(let i=0,d=0;i<cnt;i++){const r=base+i*st;for(let c=0;c<cc;c++)out[d++]=le?dv[fn](r+c*sz,true):dv[fn](r+c*sz);}
}
function readAccessor(g,bin,idx){
const accs=g&&g.accessors;if(!isA(accs)||!isU(idx)||idx>=accs.length)ra("acc OOB");
const acc=accs[idx];if(!acc||typeof acc!=="object")ra("bad acc");
const ci=CI[acc.componentType],cc=TC[acc.type];if(!ci||!cc||!isU(acc.count))ra("bad meta");
const u8=toU8(bin),eb=cc*ci[1],tot=acc.count*cc;
if(!isU(tot)||tot>MAX_ACC_ELEMS||tot*ci[1]>MAX_ACC_BYTES)ra("cap");
let out;
if(acc.bufferView!=null){
const v=chkBv(g,u8.byteLength,acc.bufferView),ao=acc.byteOffset??0;
if(!isU(ao)||ao>v.bl)ra("bad off");
const st=v.bv.byteStride??eb;if(!isU(st)||st<eb)ra("bad stride");
const req=acc.count===0?ao:ao+(acc.count-1)*st+eb;if(req>v.bl||v.bo+req>u8.byteLength)ra("OOB");
const abs=u8.byteOffset+v.bo+ao;
if(st===eb&&!acc.sparse&&abs%ci[1]===0)out=new ci[0](u8.buffer,abs,tot);
else{out=new ci[0](tot);rdEl(new DataView(u8.buffer,u8.byteOffset,u8.byteLength),v.bo+ao,acc.count,cc,st,ci,out);}
}else out=new ci[0](tot);
if(acc.sparse){
const sp=acc.sparse;if(!sp||typeof sp!=="object"||!isU(sp.count)||sp.count>acc.count||!sp.indices||!sp.values)ra("bad sparse");
const ic=sp.indices.componentType,ici=CI[ic];if(!ici||(ic!==5121&&ic!==5123&&ic!==5125))ra("sparse idx");
const iv=chkBv(g,u8.byteLength,sp.indices.bufferView),io=sp.indices.byteOffset??0;
if(!isU(io)||io+sp.count*ici[1]>iv.bl)ra("sparse iOOB");
const vv=chkBv(g,u8.byteLength,sp.values.bufferView),vo=sp.values.byteOffset??0;
if(!isU(vo)||vo+sp.count*eb>vv.bl)ra("sparse vOOB");
const dv=new DataView(u8.buffer,u8.byteOffset,u8.byteLength),si=new ici[0](sp.count),sv=new ci[0](sp.count*cc);
rdEl(dv,iv.bo+io,sp.count,1,ici[1],ici,si);rdEl(dv,vv.bo+vo,sp.count,cc,eb,ci,sv);
for(let i=0;i<sp.count;i++){const t=si[i];if(t<0||t>=acc.count)ra("sparse OOB");for(let c=0;c<cc;c++)out[t*cc+c]=sv[i*cc+c];}
}
return out;
}
function rdF32(g,bin,idx){
const r=readAccessor(g,bin,idx),acc=g.accessors[idx];if(r instanceof Float32Array)return r;
const o=F32(r.length),sc=acc.normalized?1/CI[acc.componentType][3]:1,sg=acc.normalized&&(acc.componentType===5120||acc.componentType===5122);
for(let i=0;i<r.length;i++)o[i]=sg?Math.max(-1,r[i]*sc):r[i]*sc;return o;
}

function chkRelUrl(u){if(typeof u!=="string"||!u.startsWith("/")||u.startsWith("//")||u.includes("\\"))throw new Error("URL must be a same-origin relative path");}
const m4Id=o=>{o.fill(0);o[0]=o[5]=o[10]=o[15]=1;return o;};
function m4Mul(o,a,b){
const a00=a[0],a01=a[1],a02=a[2],a03=a[3],a10=a[4],a11=a[5],a12=a[6],a13=a[7],a20=a[8],a21=a[9],a22=a[10],a23=a[11],a30=a[12],a31=a[13],a32=a[14],a33=a[15];
for(let i=0;i<4;i++){const k=i*4,b0=b[k],b1=b[k+1],b2=b[k+2],b3=b[k+3];o[k]=a00*b0+a10*b1+a20*b2+a30*b3;o[k+1]=a01*b0+a11*b1+a21*b2+a31*b3;o[k+2]=a02*b0+a12*b1+a22*b2+a32*b3;o[k+3]=a03*b0+a13*b1+a23*b2+a33*b3;}
return o;
}
function m4TRS(o,t,q,s){
const x=q[0],y=q[1],z=q[2],w=q[3],x2=x+x,y2=y+y,z2=z+z,xx=x*x2,xy=x*y2,xz=x*z2,yy=y*y2,yz=y*z2,zz=z*z2,wx=w*x2,wy=w*y2,wz=w*z2,sx=s[0],sy=s[1],sz=s[2];
o[0]=(1-yy-zz)*sx;o[1]=(xy+wz)*sx;o[2]=(xz-wy)*sx;o[3]=0;o[4]=(xy-wz)*sy;o[5]=(1-xx-zz)*sy;o[6]=(yz+wx)*sy;o[7]=0;o[8]=(xz+wy)*sz;o[9]=(yz-wx)*sz;o[10]=(1-xx-yy)*sz;o[11]=0;o[12]=t[0];o[13]=t[1];o[14]=t[2];o[15]=1;return o;
}
function m4Persp(o,fv,asp,n,f){const k=1/Math.tan(fv*0.5),nf=1/(n-f);o.fill(0);o[0]=k/asp;o[5]=k;o[10]=(f+n)*nf;o[11]=-1;o[14]=2*f*n*nf;return o;}
function m4Look(o,e,c,u){
let zx=e[0]-c[0],zy=e[1]-c[1],zz=e[2]-c[2],zl=HY(zx,zy,zz)||1;zx/=zl;zy/=zl;zz/=zl;
let xx=u[1]*zz-u[2]*zy,xy=u[2]*zx-u[0]*zz,xz=u[0]*zy-u[1]*zx,xl=HY(xx,xy,xz)||1;xx/=xl;xy/=xl;xz/=xl;
const yx=zy*xz-zz*xy,yy=zz*xx-zx*xz,yz=zx*xy-zy*xx;
o[0]=xx;o[1]=yx;o[2]=zx;o[3]=0;o[4]=xy;o[5]=yy;o[6]=zy;o[7]=0;o[8]=xz;o[9]=yz;o[10]=zz;o[11]=0;
o[12]=-(xx*e[0]+xy*e[1]+xz*e[2]);o[13]=-(yx*e[0]+yy*e[1]+yz*e[2]);o[14]=-(zx*e[0]+zy*e[1]+zz*e[2]);o[15]=1;return o;
}
function qMul(o,a,b){const ax=a[0],ay=a[1],az=a[2],aw=a[3],bx=b[0],by=b[1],bz=b[2],bw=b[3];o[0]=aw*bx+ax*bw+ay*bz-az*by;o[1]=aw*by-ax*bz+ay*bw+az*bx;o[2]=aw*bz+ax*by-ay*bx+az*bw;o[3]=aw*bw-ax*bx-ay*by-az*bz;return o;}
function qNorm(o,q){const l=HY(q[0],q[1],q[2],q[3])||1;o[0]=q[0]/l;o[1]=q[1]/l;o[2]=q[2]/l;o[3]=q[3]/l;return o;}
function qConj(o,q){o[0]=-q[0];o[1]=-q[1];o[2]=-q[2];o[3]=q[3];return o;}
function qSlerp(o,a,b,t){
let bx=b[0],by=b[1],bz=b[2],bw=b[3],d=a[0]*bx+a[1]*by+a[2]*bz+a[3]*bw;
if(d<0){d=-d;bx=-bx;by=-by;bz=-bz;bw=-bw;}
if(d>.9995){o[0]=a[0]+t*(bx-a[0]);o[1]=a[1]+t*(by-a[1]);o[2]=a[2]+t*(bz-a[2]);o[3]=a[3]+t*(bw-a[3]);return qNorm(o,o);}
const th=Math.acos(clamp(d,-1,1)),s=SN(th),s0=SN((1-t)*th)/s,s1=SN(t*th)/s;
o[0]=s0*a[0]+s1*bx;o[1]=s0*a[1]+s1*by;o[2]=s0*a[2]+s1*bz;o[3]=s0*a[3]+s1*bw;return o;
}
function qEuler(o,rx,ry,rz){
const cx=CS(rx*.5),sx=SN(rx*.5),cy=CS(ry*.5),sy=SN(ry*.5),cz=CS(rz*.5),sz=SN(rz*.5);
o[0]=sx*cy*cz+cx*sy*sz;o[1]=cx*sy*cz-sx*cy*sz;o[2]=cx*cy*sz+sx*sy*cz;o[3]=cx*cy*cz-sx*sy*sz;return o;
}
function qAxis(o,ax,ay,az,r){const l=HY(ax,ay,az);if(l<1e-6){o[0]=o[1]=o[2]=0;o[3]=1;return o;}const s=SN(r*.5)/l;o[0]=ax*s;o[1]=ay*s;o[2]=az*s;o[3]=CS(r*.5);return o;}
function qFromTo(o,ax,ay,az,bx,by,bz){
const d=clamp(ax*bx+ay*by+az*bz,-1,1);
if(d>.99999){o[0]=o[1]=o[2]=0;o[3]=1;return o;}
if(d<-.99999){let px=0,py=-az,pz=ay;if(HY(px,py,pz)<1e-4){px=-az;py=0;pz=ax;}return qAxis(o,px,py,pz,Math.PI);}
o[0]=ay*bz-az*by;o[1]=az*bx-ax*bz;o[2]=ax*by-ay*bx;o[3]=1+d;return qNorm(o,o);
}
function v3Rot(o,vx,vy,vz,q){const qx=q[0],qy=q[1],qz=q[2],qw=q[3],tx=2*(qy*vz-qz*vy),ty=2*(qz*vx-qx*vz),tz=2*(qx*vy-qy*vx);o[0]=vx+qw*tx+(qy*tz-qz*ty);o[1]=vy+qw*ty+(qz*tx-qx*tz);o[2]=vz+qw*tz+(qx*ty-qy*tx);return o;}
function m4ToQ(o,m){
const sx=HY(m[0],m[1],m[2])||1,sy=HY(m[4],m[5],m[6])||1,sz=HY(m[8],m[9],m[10])||1;
const m00=m[0]/sx,m01=m[1]/sx,m02=m[2]/sx,m10=m[4]/sy,m11=m[5]/sy,m12=m[6]/sy,m20=m[8]/sz,m21=m[9]/sz,m22=m[10]/sz,tr=m00+m11+m22;
if(tr>0){const s=.5/SQ(tr+1);o[3]=.25/s;o[0]=(m12-m21)*s;o[1]=(m20-m02)*s;o[2]=(m01-m10)*s;}
else if(m00>m11&&m00>m22){const s=2*SQ(1+m00-m11-m22);o[3]=(m12-m21)/s;o[0]=.25*s;o[1]=(m10+m01)/s;o[2]=(m20+m02)/s;}
else if(m11>m22){const s=2*SQ(1+m11-m00-m22);o[3]=(m20-m02)/s;o[0]=(m10+m01)/s;o[1]=.25*s;o[2]=(m21+m12)/s;}
else{const s=2*SQ(1+m22-m00-m11);o[3]=(m01-m10)/s;o[0]=(m20+m02)/s;o[1]=(m21+m12)/s;o[2]=.25*s;}
return qNorm(o,o);
}

const VS=`#version 300 es
precision highp float;
layout(location=0)in vec3 a_p;layout(location=1)in vec3 a_n;layout(location=2)in vec2 a_u;layout(location=3)in vec4 a_j;layout(location=4)in vec4 a_w;
uniform mat4 u_vp,u_m;uniform int u_sk,u_jc;uniform sampler2D u_jt;
out vec3 v_p,v_n;out vec2 v_u;
mat4 fj(int i){int j=clamp(i,0,max(0,u_jc-1));return mat4(texelFetch(u_jt,ivec2(0,j),0),texelFetch(u_jt,ivec2(1,j),0),texelFetch(u_jt,ivec2(2,j),0),texelFetch(u_jt,ivec2(3,j),0));}
void main(){
mat4 M=u_m;
if(u_sk==1){vec4 w=a_w;float s=w.x+w.y+w.z+w.w;if(s>1e-5){w/=s;M=fj(int(a_j.x+.5))*w.x+fj(int(a_j.y+.5))*w.y+fj(int(a_j.z+.5))*w.z+fj(int(a_j.w+.5))*w.w;}}
vec4 p=M*vec4(a_p,1.);v_p=p.xyz;v_n=normalize(mat3(M)*a_n);v_u=a_u;gl_Position=u_vp*p;
}`;
const FS=`#version 300 es
precision highp float;
in vec3 v_p,v_n;in vec2 v_u;
uniform sampler2D u_tex;uniform vec4 u_bc;uniform vec3 u_sc,u_rc,u_ld,u_cp;uniform float u_tn,u_sh,u_ac;uniform int u_mk;
out vec4 o;
void main(){
vec4 c=texture(u_tex,v_u)*u_bc;if(u_mk==1&&c.a<u_ac)discard;
vec3 N=normalize(gl_FrontFacing?v_n:-v_n),L=normalize(u_ld),V=normalize(u_cp-v_p);
float f=mix(.45,.06,clamp(u_tn,0.,1.)),lit=smoothstep(u_sh-f,u_sh+f,dot(N,L));
vec3 rgb=mix(c.rgb*u_sc,c.rgb,lit)*mix(vec3(.86,.88,.96),vec3(1.03,1.01,.98),N.y*.5+.5);
rgb+=u_rc*pow(clamp(1.-max(dot(N,V),0.),0.,1.),3.6)*(.28+.45*lit);
o=vec4(rgb*c.a,c.a);
}`;

const VMAP={a:"aa",aa:"aa",i:"ih",ih:"ih",u:"ou",ou:"ou",e:"ee",ee:"ee",o:"oh",oh:"oh"};
const VOWS=["aa","ih","ou","ee","oh"],BKS=["blink","blinkLeft","blinkRight"];
const VRM0_MAP=Object.assign({blink:"blink",blink_l:"blinkLeft",blinkleft:"blinkLeft",blink_r:"blinkRight",blinkright:"blinkRight",joy:"happy",happy:"happy",fun:"relaxed",relaxed:"relaxed",sorrow:"sad",sad:"sad",angry:"angry",surprised:"surprised",neutral:"neutral"},VMAP);
const E_SR=["serious",{serious:.85},{angry:.25}],E_JT=["jitome",{jitome:.85},{relaxed:.5}],E_SP=["sparkle",{sparkle:.8,happy:.55},{happy:.9}];
const EMO_MAP={neutral:{},warm:["shy",{happy:.35,shy:.55},{happy:.45,relaxed:.25}],gentle:{relaxed:.55,happy:.2},cheerful:["sparkle",{happy:.75,sparkle:.65},{happy:.85}],happy:{happy:.85},relaxed:{relaxed:.7},proud:["smug",{smug:.75,happy:.25},{happy:.35,relaxed:.3}],curious:{surprised:.45},surprised:{surprised:.8},sleepy:{relaxed:.4,blink:.45},worried:["teary",{sad:.45,teary:.55},{sad:.55}],sad:{sad:.75},angry:{angry:.75},shy:["shy",{shy:.85,happy:.2},{happy:.35,relaxed:.3}],serious:E_SR,focused:E_SR,jitome:E_JT,teasing:E_JT,sparkle:E_SP,excited:E_SP,smug:["smug",{smug:.8,happy:.2},{happy:.35,relaxed:.3}],teary:["teary",{teary:.8,sad:.35},{sad:.7}]};
const AXES={X:[1,0,0],Y:[0,1,0],Z:[0,0,1],PositiveX:[1,0,0],NegativeX:[-1,0,0],PositiveY:[0,1,0],NegativeY:[0,-1,0],PositiveZ:[0,0,1],NegativeZ:[0,0,-1]};
function addDelta(dst,m,w){const ix=m.ix,vl=m.vl;for(let k=0;k<ix.length;k++){const o=ix[k]*3,s=k*3;dst[o]+=vl[s]*w;dst[o+1]+=vl[s+1]*w;dst[o+2]+=vl[s+2]*w;}}

class VrmStageRenderer{
constructor(canvas,opts){
this.canvas=canvas;this.opts=opts||{};this._disposed=false;
const gl=canvas.getContext("webgl2",{alpha:true,antialias:true,premultipliedAlpha:true,depth:true});
if(!gl||(gl.isContextLost&&gl.isContextLost()))throw new Error("WebGL2 unavailable");
this.gl=gl;this._res={b:[],v:[],t:[],s:[],p:[]};this._initProg();
this._white=this._solidTex(255,255,255,255);this._dummyJ=this._jointTex(1);
this.vrmVersion=0;this._rootYaw=0;this._rst();
this._eye=F32([0,1.35,1.5]);this._tgt=F32([0,1.25,0]);this._vx=this._vy=0;this._vz=1;this._pe=F32(3);this._pt=F32(3);
this._view=m4Id(F32(16));this._proj=m4Id(F32(16));this._vp=m4Id(F32(16));
this._t=this._lipO=this._blL=this._blR=this._gx=this._gy=this._cgx=this._cgy=0;this._lipV="n";this._emo="neutral";
this._q1=F32(4);this._q2=F32(4);this._q3=F32(4);this._v1=F32(3);this._v2=F32(3);this._m1=F32(16);
}
_rst(){this.nodes=[];this.roots=[];this.order=[];this.constraints=[];this.skins=[];this.prims=[];this.mats=[];this.texs=[];this.humanoid={};this.exprs={};this.exprMeta={};this._armPose=[];this._ec={};this._lkM=1;this._loaded=false;this._bust=null;}
_sh(type,src){
const gl=this.gl,s=gl.createShader(type);gl.shaderSource(s,src);gl.compileShader(s);
if(!gl.getShaderParameter(s,gl.COMPILE_STATUS)){const e=gl.getShaderInfoLog(s)||"sh";gl.deleteShader(s);throw new Error(e);}
this._res.s.push(s);return s;
}
_initProg(){
const gl=this.gl,p=gl.createProgram();
gl.attachShader(p,this._sh(gl.VERTEX_SHADER,VS));gl.attachShader(p,this._sh(gl.FRAGMENT_SHADER,FS));gl.linkProgram(p);
if(!gl.getProgramParameter(p,gl.LINK_STATUS)){const e=gl.getProgramInfoLog(p)||"link";gl.deleteProgram(p);throw new Error(e);}
this._res.p.push(p);this._prog=p;this._u={};
for(const n of "u_vp u_m u_sk u_jc u_jt u_tex u_bc u_sc u_rc u_ld u_cp u_tn u_sh u_ac u_mk".split(" "))this._u[n]=gl.getUniformLocation(p,n);
}
_tp(t,a,b){this.gl.texParameteri(t,a,b);}
_solidTex(r,g,b,a){
const gl=this.gl,T=gl.TEXTURE_2D,t=gl.createTexture();gl.bindTexture(T,t);
gl.texImage2D(T,0,gl.RGBA,1,1,0,gl.RGBA,gl.UNSIGNED_BYTE,new Uint8Array([r,g,b,a]));
this._tp(T,gl.TEXTURE_MIN_FILTER,gl.NEAREST);this._tp(T,gl.TEXTURE_MAG_FILTER,gl.NEAREST);
this._res.t.push(t);return t;
}
_jointTex(jc){
const gl=this.gl,T=gl.TEXTURE_2D,h=MX(1,jc),t=gl.createTexture(),d=F32(h*16);
for(let i=0;i<h;i++)d[i*16]=d[i*16+5]=d[i*16+10]=d[i*16+15]=1;
gl.bindTexture(T,t);this._tp(T,gl.TEXTURE_MIN_FILTER,gl.NEAREST);this._tp(T,gl.TEXTURE_MAG_FILTER,gl.NEAREST);
this._tp(T,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);this._tp(T,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE);
gl.texImage2D(T,0,gl.RGBA32F,4,h,0,gl.RGBA,gl.FLOAT,d);this._res.t.push(t);return t;
}
_clearScene(){
const gl=this.gl,kp=new Set([this._white,this._dummyJ]);
for(const b of this._res.b)gl.deleteBuffer(b);for(const v of this._res.v)gl.deleteVertexArray(v);
for(const t of this._res.t)if(!kp.has(t))gl.deleteTexture(t);
this._res.b=[];this._res.v=[];this._res.t=[this._white,this._dummyJ];this._rst();
}
async load(src){return typeof src==="string"?this.loadFromUrl(src):this.loadFromArrayBuffer(src);}
async loadFromUrl(url){
chkRelUrl(url);const r=await fetch(url,{cache:"no-store"});
if(!r.ok)throw new Error("VRM fetch "+r.status);return this.loadFromArrayBuffer(await r.arrayBuffer());
}
async loadFromArrayBuffer(buf){
if(this._disposed)return false;
this._clearScene();const{gltf,bin}=parseGlb(buf),ext=gltf.extensions||{};
this.vrmVersion=ext.VRMC_vrm?1:ext.VRM?.9:0;this._rootYaw=this.vrmVersion===.9?Math.PI:0;
await this._loadTexs(gltf,bin);if(this._disposed)return false;
this._loadMats(gltf);this._loadNodes(gltf);this._loadHumanoid(gltf);this._loadExprs(gltf);this._loadSkins(gltf,bin);this._loadMeshes(gltf,bin);
this._updateXforms(false);this._calcArms();this._initBustPhysics();this._updateXforms(true);this._autoFrame();
this._loaded=true;return true;
}
async _loadTexs(gltf,bin){
const gl=this.gl,T=gl.TEXTURE_2D,imgs=gltf.images||[],bms=new Array(imgs.length).fill(null);
await Promise.all(imgs.map(async(im,i)=>{
if(!im||im.bufferView===void 0)return;
try{
const v=chkBv(gltf,bin.byteLength,im.bufferView),bl=new Blob([bin.subarray(v.bo,v.bo+v.bl)],{type:im.mimeType||"image/png"});
if(typeof createImageBitmap==="function")bms[i]=await createImageBitmap(bl);
else{const u=URL.createObjectURL(bl);try{bms[i]=await new Promise((res,rej)=>{const e=new Image();e.onload=()=>res(e);e.onerror=rej;e.src=u;});}finally{URL.revokeObjectURL(u);}}
}catch(e){}
}));
if(this._disposed){for(const b of bms)if(b&&b.close)b.close();return;}
const sps=gltf.samplers||[];
this.texs=(gltf.textures||[]).map(t=>{
const bm=t&&t.source!==void 0?bms[t.source]:null;if(!bm)return this._white;
const tx=gl.createTexture();gl.bindTexture(T,tx);gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL,false);gl.texImage2D(T,0,gl.RGBA,gl.RGBA,gl.UNSIGNED_BYTE,bm);
const sp=(t.sampler!==void 0&&sps[t.sampler])||{};
this._tp(T,gl.TEXTURE_WRAP_S,sp.wrapS||gl.REPEAT);this._tp(T,gl.TEXTURE_WRAP_T,sp.wrapT||gl.REPEAT);
this._tp(T,gl.TEXTURE_MAG_FILTER,sp.magFilter||gl.LINEAR);
const mf=sp.minFilter||gl.LINEAR_MIPMAP_LINEAR;this._tp(T,gl.TEXTURE_MIN_FILTER,mf);
if(mf>=9984&&mf<=9987)gl.generateMipmap(T);this._res.t.push(tx);return tx;
});
for(const b of bms)if(b&&b.close)b.close();
}
_loadMats(gltf){
const v0p=(gltf.extensions&&gltf.extensions.VRM&&gltf.extensions.VRM.materialProperties)||[];
this.mats=(gltf.materials||[]).map((m,i)=>{
const pbr=(m&&m.pbrMetallicRoughness)||{},bc=isA(pbr.baseColorFactor)?pbr.baseColorFactor:[1,1,1,1];
let ti=pbr.baseColorTexture?pbr.baseColorTexture.index:-1,sc=[.78,.74,.84],rc=[.22,.28,.42],tn=.72,sh=-.05,ds=!!(m&&m.doubleSided),am=(m&&m.alphaMode)||"OPAQUE",ac=m&&isN(m.alphaCutoff)?m.alphaCutoff:.5;
const mt=m&&m.extensions&&m.extensions.VRMC_materials_mtoon;
if(mt){if(isA(mt.shadeColorFactor))sc=mt.shadeColorFactor.slice(0,3);if(isN(mt.shadingToonyFactor))tn=mt.shadingToonyFactor;if(isN(mt.shadingShiftFactor))sh=mt.shadingShiftFactor;if(isA(mt.parametricRimColorFactor))rc=mt.parametricRimColorFactor.slice(0,3);}
const v0=v0p[i];
if(v0){const vp=v0.vectorProperties,tp=v0.textureProperties,fp=v0.floatProperties;if(vp){if(isA(vp._ShadeColor))sc=vp._ShadeColor.slice(0,3);if(isA(vp._RimColor))rc=vp._RimColor.slice(0,3);}if(tp&&isN(tp._MainTex)&&ti<0)ti=tp._MainTex;if(fp){if(fp._CullMode===0)ds=true;if(fp._BlendMode===1)am="MASK";else if(fp._BlendMode===2||fp._BlendMode===3)am="BLEND";}}
return{bc:F32([bc[0],bc[1],bc[2],bc[3]??1]),sc:F32(sc),rc:F32(rc),tn,sh,ds,am,ac,tex:ti>=0&&this.texs[ti]?this.texs[ti]:this._white};
});
}
_loadNodes(gltf){
const rn=isA(gltf.nodes)?gltf.nodes:[];if(rn.length>MAX_NODES)rng("node limit");
this.nodes=rn.map((n,i)=>{
const nd={idx:i,name:String(n.name||""),parent:-1,ch:isA(n.children)?n.children.slice():[],mesh:isN(n.mesh)?n.mesh:-1,skin:isN(n.skin)?n.skin:-1,
rT:F32(n.translation||[0,0,0]),rR:qNorm(F32(4),n.rotation||[0,0,0,1]),rS:F32(n.scale||[1,1,1]),
cT:F32(n.translation||[0,0,0]),cR:qNorm(F32(4),n.rotation||[0,0,0,1]),cS:F32(n.scale||[1,1,1]),loc:m4Id(F32(16)),w:m4Id(F32(16)),wR:F32([0,0,0,1])};
if(isA(n.matrix)&&n.matrix.length===16){
const M=n.matrix;nd.rT.set([M[12],M[13],M[14]]);nd.cT.set(nd.rT);m4ToQ(nd.rR,M);nd.cR.set(nd.rR);
nd.rS.set([Math.hypot(M[0],M[1],M[2])||1,Math.hypot(M[4],M[5],M[6])||1,Math.hypot(M[8],M[9],M[10])||1]);nd.cS.set(nd.rS);
}
const nc=n.extensions&&n.extensions.VRMC_node_constraint&&n.extensions.VRMC_node_constraint.constraint;
if(nc&&typeof nc==="object"){
if(nc.rotation)this.constraints.push({t:i,k:"rot",s:nc.rotation.source,w:nc.rotation.weight??1});
else if(nc.roll)this.constraints.push({t:i,k:"roll",s:nc.roll.source,ax:nc.roll.rollAxis||"Z",w:nc.roll.weight??1});
else if(nc.aim)this.constraints.push({t:i,k:"aim",s:nc.aim.source,ax:nc.aim.aimAxis||"PositiveZ",w:nc.aim.weight??1});
}
return nd;
});
const hasP=new Uint8Array(this.nodes.length);for(const n of this.nodes)for(const c of n.ch)if(this.nodes[c])hasP[c]=1;
const sc=gltf.scenes&&gltf.scenes[isN(gltf.scene)?gltf.scene:0];
this.roots=sc&&isA(sc.nodes)?sc.nodes.filter(i=>this.nodes[i]):this.nodes.filter(n=>!hasP[n.idx]).map(n=>n.idx);
const vis=new Uint8Array(this.nodes.length),ord=[];
for(const r of this.roots){
if(!this.nodes[r]||vis[r])continue;const stk=[[r,-1]];
while(stk.length){const[i,p]=stk.pop();if(!this.nodes[i]||vis[i])continue;vis[i]=1;this.nodes[i].parent=p;ord.push(i);const ch=this.nodes[i].ch;for(let k=ch.length-1;k>=0;k--)if(this.nodes[ch[k]]&&!vis[ch[k]])stk.push([ch[k],i]);}
}
this.order=ord;
}
_loadHumanoid(gltf){
const e=gltf.extensions||{},m={};
if(e.VRMC_vrm&&e.VRMC_vrm.humanoid&&e.VRMC_vrm.humanoid.humanBones){const hb=e.VRMC_vrm.humanoid.humanBones;for(const k in hb)if(hb[k]&&isN(hb[k].node))m[k]=hb[k].node;}
else if(e.VRM&&e.VRM.humanoid&&isA(e.VRM.humanoid.humanBones))for(const b of e.VRM.humanoid.humanBones)if(b&&b.bone&&isN(b.node))m[b.bone]=b.node;
this.humanoid=m;
}
_loadExprs(gltf){
const e=gltf.extensions||{},ex={},em={},ov=v=>v==="block"?2:v==="blend"?1:0,add=(k,b)=>{(ex[k]||(ex[k]=[])).push(b);};
if(e.VRMC_vrm&&e.VRMC_vrm.expressions){
const gs=Object.assign({},e.VRMC_vrm.expressions.custom||{},e.VRMC_vrm.expressions.preset||{});
for(const k in gs){
const g=gs[k];if(!g)continue;const ob=ov(g.overrideBlink),om=ov(g.overrideMouth),ol=ov(g.overrideLookAt);if(ob||om||ol)em[k]=[ob,om,ol];
if(isA(g.morphTargetBinds))for(const b of g.morphTargetBinds)if(isN(b.node)&&isN(b.index))add(k,{n:b.node,m:-1,i:b.index,w:isN(b.weight)?b.weight:1});
}
}
if(e.VRM&&e.VRM.blendShapeMaster&&isA(e.VRM.blendShapeMaster.blendShapeGroups)){
for(const g of e.VRM.blendShapeMaster.blendShapeGroups){
if(!g||!isA(g.binds))continue;
const rk=String(g.presetName&&g.presetName!=="unknown"?g.presetName:(g.name||"")).toLowerCase(),k=VRM0_MAP[rk]||rk;if(!k)continue;
for(const b of g.binds)if(isN(b.mesh)&&isN(b.index))add(k,{n:-1,m:b.mesh,i:b.index,w:isN(b.weight)?(b.weight>1?b.weight*.01:b.weight):1});
}
}
this.exprs=ex;this.exprMeta=em;
}
_loadSkins(gltf,bin){
const mt=this.gl&&this.gl.getParameter?Number(this.gl.getParameter(this.gl.MAX_TEXTURE_SIZE))||MAX_SKIN_JOINTS:MAX_SKIN_JOINTS,maxJ=Math.min(MAX_SKIN_JOINTS,Math.max(1,mt));
this.skins=(gltf.skins||[]).map(s=>{
const js=isA(s.joints)?s.joints.slice():[];if(js.length>maxJ)rng("joint limit");
let ibms;if(isN(s.inverseBindMatrices))ibms=rdF32(gltf,bin,s.inverseBindMatrices);
else{ibms=F32(js.length*16);for(let i=0;i<js.length;i++)ibms[i*16]=ibms[i*16+5]=ibms[i*16+10]=ibms[i*16+15]=1;}
return{js,ibms,data:F32(Math.max(1,js.length)*16),tex:this._jointTex(js.length)};
});
}
_calcNorms(pos,idx){
const n=F32(pos.length),cnt=idx?idx.length:pos.length/3;
for(let i=0;i+2<cnt;i+=3){
const a=(idx?idx[i]:i)*3,b=(idx?idx[i+1]:i+1)*3,c=(idx?idx[i+2]:i+2)*3;
if(a+2>=pos.length||b+2>=pos.length||c+2>=pos.length)continue;
const ax=pos[b]-pos[a],ay=pos[b+1]-pos[a+1],az=pos[b+2]-pos[a+2],bx=pos[c]-pos[a],by=pos[c+1]-pos[a+1],bz=pos[c+2]-pos[a+2];
const nx=ay*bz-az*by,ny=az*bx-ax*bz,nz=ax*by-ay*bx;
n[a]+=nx;n[a+1]+=ny;n[a+2]+=nz;n[b]+=nx;n[b+1]+=ny;n[b+2]+=nz;n[c]+=nx;n[c+1]+=ny;n[c+2]+=nz;
}
for(let i=0;i<n.length;i+=3){const l=HY(n[i],n[i+1],n[i+2])||1;n[i]/=l;n[i+1]/=l;n[i+2]/=l;}return n;
}
_packDelta(arr){
const ix=[],vl=[];
for(let i=0,v=0;i<arr.length;i+=3,v++)if(AB(arr[i])>1e-6||AB(arr[i+1])>1e-6||AB(arr[i+2])>1e-6){ix.push(v);vl.push(arr[i],arr[i+1],arr[i+2]);}
return{ix:new Uint32Array(ix),vl:F32(vl)};
}
_loadMeshes(gltf,bin){
const u=this.gl,S=u.STATIC_DRAW,D=u.DYNAMIC_DRAW,A=u.ARRAY_BUFFER,ms=gltf.meshes||[];
const defM={bc:F32([.92,.92,.96,1]),sc:F32([.74,.72,.82]),rc:F32([.2,.25,.4]),tn:.7,sh:-.05,ds:false,am:"OPAQUE",ac:.5,tex:this._white};
const vbo=(arr,loc,sz,usg)=>{const b=u.createBuffer();u.bindBuffer(A,b);u.bufferData(A,arr,usg||S);u.enableVertexAttribArray(loc);u.vertexAttribPointer(loc,sz,u.FLOAT,false,0,0);this._res.b.push(b);return b;};
for(const nd of this.nodes){
if(nd.mesh<0||!ms[nd.mesh])continue;
for(const p of (ms[nd.mesh].primitives||[])){
if(p.mode!==void 0&&p.mode!==4)continue;const at=p.attributes||{};if(!isN(at.POSITION))continue;
const pos=F32(rdF32(gltf,bin,at.POSITION)),vc=pos.length/3;let ix=null,it=0;
if(isN(p.indices)){const r=readAccessor(gltf,bin,p.indices);if(r instanceof Uint8Array){ix=new Uint16Array(r);it=u.UNSIGNED_SHORT;}else if(r instanceof Uint16Array){ix=r;it=u.UNSIGNED_SHORT;}else{ix=new Uint32Array(r);it=u.UNSIGNED_INT;}}
const norm=isN(at.NORMAL)?F32(rdF32(gltf,bin,at.NORMAL)):this._calcNorms(pos,ix),uv=isN(at.TEXCOORD_0)?rdF32(gltf,bin,at.TEXCOORD_0):F32(vc*2);
let js=null,ws=null;
if(nd.skin>=0&&isN(at.JOINTS_0)&&isN(at.WEIGHTS_0)){const rj=readAccessor(gltf,bin,at.JOINTS_0);js=F32(rj.length);for(let i=0;i<rj.length;i++)js[i]=rj[i];ws=rdF32(gltf,bin,at.WEIGHTS_0);}
const mps=(p.targets||[]).map(t=>({p:isN(t.POSITION)?this._packDelta(rdF32(gltf,bin,t.POSITION)):null,n:isN(t.NORMAL)?this._packDelta(rdF32(gltf,bin,t.NORMAL)):null}));
const vao=u.createVertexArray();u.bindVertexArray(vao);this._res.v.push(vao);
const hm=mps.length>0,hnm=mps.some(m=>!!m.n),pb=vbo(pos,0,3,hm?D:S),nb=vbo(norm,1,3,hnm?D:S);vbo(uv,2,2,S);
if(js&&ws){vbo(js,3,4,S);vbo(ws,4,4,S);}else{u.disableVertexAttribArray(3);u.vertexAttrib4f(3,0,0,0,0);u.disableVertexAttribArray(4);u.vertexAttrib4f(4,1,0,0,0);}
if(ix){const eb=u.createBuffer();u.bindBuffer(u.ELEMENT_ARRAY_BUFFER,eb);u.bufferData(u.ELEMENT_ARRAY_BUFFER,ix,S);this._res.b.push(eb);}
u.bindVertexArray(null);
this.prims.push({ni:nd.idx,mi:nd.mesh,si:js?nd.skin:-1,vao,cnt:ix?ix.length:vc,it,mat:(isN(p.material)&&this.mats[p.material])||defM,pb,nb,bp:pos,bn:norm,wp:hm?F32(pos):null,wn:hnm?F32(norm):null,hnm,mps,w:F32(mps.length),lw:F32(mps.length)});
}
}
this.prims.sort((a,b)=>(a.mat.am==="BLEND"?1:0)-(b.mat.am==="BLEND"?1:0));
}
_calcArms(){
for(const [uK,lK] of [["leftUpperArm","leftLowerArm"],["rightUpperArm","rightLowerArm"]]){
const ui=this.humanoid[uK],li=this.humanoid[lK];if(ui===void 0||li===void 0)continue;
const u=this.nodes[ui],l=this.nodes[li];if(!u||!l)continue;
let dx=l.w[12]-u.w[12],dy=l.w[13]-u.w[13],dz=l.w[14]-u.w[14],ln=HY(dx,dy,dz);if(ln<1e-4||dy/ln<-.5)continue;
let ax=dz/ln,az=-dx/ln,al=HY(ax,az);if(al<1e-4)continue;
const pR=u.parent>=0?this.nodes[u.parent].wR:[0,0,0,1],la=v3Rot(F32(3),ax/al,0,az/al,qConj(F32(4),pR));
this._armPose.push({i:ui,q:qAxis(F32(4),la[0],la[1],la[2],.92)});
}
}
_autoFrame(){
const hd=this.nodes[this.humanoid.head],hp=this.nodes[this.humanoid.hips];
if(hd&&hp){
const sp=MX(.32,AB(hd.w[13]-hp.w[13])),cx=hd.w[12],cy=hp.w[13]+sp*.72,cz=hd.w[14];
const asp=this.canvas.width/MX(1,this.canvas.height),dist=(sp*1.04/Math.tan(15*Math.PI/180))/Math.min(1,asp*1.15);
this._tgt.set([cx,cy,cz]);this._eye.set([cx,cy+sp*.06,cz+MX(.75,dist)]);return;
}
let x0=1e9,y0=1e9,z0=1e9,x1=-1e9,y1=-1e9,z1=-1e9;
for(const p of this.prims){
const M=this.nodes[p.ni].w,a=p.bp,st=MX(3,Math.floor(a.length/600)*3);
for(let i=0;i<a.length;i+=st){
const x=a[i],y=a[i+1],z=a[i+2],wx=M[0]*x+M[4]*y+M[8]*z+M[12],wy=M[1]*x+M[5]*y+M[9]*z+M[13],wz=M[2]*x+M[6]*y+M[10]*z+M[14];
if(wx<x0)x0=wx;if(wy<y0)y0=wy;if(wz<z0)z0=wz;if(wx>x1)x1=wx;if(wy>y1)y1=wy;if(wz>z1)z1=wz;
}
}
if(x0>x1)return;
const cx=(x0+x1)*.5,cy=(y0+y1)*.5,cz=(z0+z1)*.5,r=MX(.25,HY(x1-x0,y1-y0,z1-z0)*.5);
this._tgt.set([cx,cy,cz]);this._eye.set([cx,cy,cz+r*2.6]);
}
_applyPose(){
const N=this.nodes,H=this.humanoid,q=this._q1;
for(const n of N){n.cT.set(n.rT);n.cR.set(n.rR);n.cS.set(n.rS);}
if(this._rootYaw!==0){qAxis(q,0,1,0,this._rootYaw);for(const r of this.roots)if(N[r])qMul(N[r].cR,q,N[r].rR);}
for(const ap of this._armPose)if(N[ap.i])qMul(N[ap.i].cR,ap.q,N[ap.i].cR);
const br=SN(this._t*1.6),sw=SN(this._t*.55)*.025,gx=this._cgx,gy=this._cgy,ys=this.vrmVersion===.9?-1:1;
const sp=N[H.chest??H.spine];if(sp){qEuler(q,br*.018,0,sw*.4);qMul(sp.cR,sp.cR,q);}
const nk=N[H.neck];if(nk){qEuler(q,gy*.06,gx*.09*ys,sw*.6);qMul(nk.cR,nk.cR,q);}
const hd=N[H.head];if(hd){qEuler(q,gy*.12+br*.01,gx*.18*ys,sw);qMul(hd.cR,hd.cR,q);}
const lm=this._lkM;if(lm>.001)for(const k of ["leftEye","rightEye"]){const ey=N[H[k]];if(ey){qEuler(q,gy*.14*lm,gx*.18*ys*lm,0);qMul(ey.cR,ey.cR,q);}}
}
_evalConstraints(){
if(!this.constraints.length)return;
const N=this.nodes,qD=this._q1,qI=this._q2,qO=this._q3,vD=this._v1;
for(const c of this.constraints){
const d=N[c.t],s=N[c.s];if(!d||!s)continue;const w=clamp(c.w,0,1);
if(c.k==="rot"){qConj(qI,s.rR);qMul(qD,qI,s.cR);qMul(qO,d.rR,qD);qSlerp(d.cR,d.rR,qO,w);}
else if(c.k==="roll"){qConj(qI,s.rR);qMul(qD,qI,s.cR);const ax=AXES[c.ax]||AXES.Z,pr=qD[0]*ax[0]+qD[1]*ax[1]+qD[2]*ax[2];qO[0]=ax[0]*pr;qO[1]=ax[1]*pr;qO[2]=ax[2]*pr;qO[3]=qD[3];qNorm(qO,qO);qMul(qO,d.rR,qO);qSlerp(d.cR,d.rR,qO,w);}
else if(c.k==="aim"){let dx=s.w[12]-d.w[12],dy=s.w[13]-d.w[13],dz=s.w[14]-d.w[14],ln=HY(dx,dy,dz);if(ln>1e-5){qConj(qI,d.parent>=0?N[d.parent].wR:[0,0,0,1]);v3Rot(vD,dx/ln,dy/ln,dz/ln,qI);const ax=AXES[c.ax]||AXES.PositiveZ,ar=v3Rot(this._v2,ax[0],ax[1],ax[2],d.rR);qFromTo(qD,ar[0],ar[1],ar[2],vD[0],vD[1],vD[2]);qMul(qO,qD,d.rR);qSlerp(d.cR,d.rR,qO,w);}}
}
}
_updN(n){m4TRS(n.loc,n.cT,n.cR,n.cS);if(n.parent>=0){const p=this.nodes[n.parent];m4Mul(n.w,p.w,n.loc);qMul(n.wR,p.wR,n.cR);}else{n.w.set(n.loc);n.wR.set(n.cR);}}
_updateWorlds(){const N=this.nodes;for(const i of this.order)this._updN(N[i]);}
_initBustPhysics(){
let l=null,r=null,le=null,re=null;
for(const n of this.nodes){const s=n.name;if(s==="Bust_L")l=n;else if(s==="Bust_R")r=n;else if(s==="Bust_L_end")le=n;else if(s==="Bust_R_end")re=n;}
const th=this.humanoid.upperChest??this.humanoid.chest;
if(!l||!r||!le||!re||th===void 0||!this.nodes[th]){this._bust=null;return;}
const lL=HY(le.rT[0],le.rT[1],le.rT[2]),lR=HY(re.rT[0],re.rT[1],re.rT[2]);
this._bust=lL<1e-4||lR<1e-4?null:{l,r,le,re,th,r0L:F32(le.rT),lL,r0R:F32(re.rT),lR,drv:null,active:false,enabled:true,cond:""};
}
async configureBustPhysics(cfg){
const c=cfg||{},b=this._bust;if(!b)return false;
if(c.enabled===false){b.active=b.enabled=false;if(b.drv)b.drv.enabled=false;return true;}
const D=G.ReverieNatuPyLite&&G.ReverieNatuPyLite.BustPhysicsDriver;if(!D)return false;
const u=c.coeffUrl||`/v1/avatar/natupy_coeff?volume=${encodeURIComponent(c.volume??400)}&condition=${encodeURIComponent(c.condition||"bra")}`;
chkRelUrl(u);const j=await D.loadCoeff(u,G.ReverieVrmLite._coeffCache);
if(!j||this._disposed||this._bust!==b)return false;
b.drv=new D(j,c);b.enabled=b.active=true;b.cond=b.drv.condition;return true;
}
addBodyImpulse(ax,ay,az,d){if(this._bust&&this._bust.drv)this._bust.drv.addImpulse(ax,ay,az,d);}
getBustDebugState(){const b=this._bust;return b&&b.drv?b.drv.getDebugState(b.active):{active:false,enabled:!!(b&&b.enabled),condition:(b&&b.cond)||"",lastTipL:[0,0,0],lastTipR:[0,0,0],lastStepMs:0,resets:0};}
_evalBustPhysics(dt){
const b=this._bust,th=b&&this.nodes[b.th];if(!b||!b.drv||!th)return;
this._v1[0]=th.w[12];this._v1[1]=th.w[13];this._v1[2]=th.w[14];
if(!b.drv.step(dt,this._v1,th.wR,this._rootYaw,b.l,b.r,b.r0L,b.lL,b.r0R,b.lR))return;
this._updN(b.l);this._updN(b.le);this._updN(b.r);this._updN(b.re);
}
_updateXforms(pose,dt){if(pose)this._applyPose();this._updateWorlds();if(pose&&this.constraints.length){this._evalConstraints();this._updateWorlds();this._evalConstraints();this._updateWorlds();}if(pose&&this._bust&&this._bust.active)this._evalBustPhysics(dt||.016);}
_updateSkins(){
const gl=this.gl,N=this.nodes;
for(const sk of this.skins){const n=sk.js.length;for(let i=0;i<n;i++){const jn=N[sk.js[i]],o=i*16;if(jn){m4Mul(this._m1,jn.w,sk.ibms.subarray(o,o+16));sk.data.set(this._m1,o);}}gl.bindTexture(gl.TEXTURE_2D,sk.tex);gl.texSubImage2D(gl.TEXTURE_2D,0,0,0,4,MX(1,n),gl.RGBA,gl.FLOAT,sk.data);}
}
_updateExprs(dt){
const raw=EMO_MAP[this._emo]||EMO_MAP.neutral,E=this.exprs,emo=isA(raw)?(E[raw[0]]?raw[1]:raw[2]):raw,tgt={},al=1-EX(-18*dt);
for(const k in emo)tgt[k]=emo[k];
let bM=1,mM=1,lM=1;
for(const k of new Set(Object.keys(this._ec).concat(Object.keys(tgt)))){
if(VOWS.includes(k)||BKS.includes(k))continue;
const nv=(this._ec[k]||0)+((tgt[k]||0)-(this._ec[k]||0))*al,w=nv<.001?0:nv;this._ec[k]=w;
const om=w>0&&this.exprMeta[k];if(om){if(om[0]===2)bM=0;else if(om[0]===1)bM*=1-w;if(om[1]===2)mM=0;else if(om[1]===1)mM*=1-w;if(om[2]===2)lM=0;else if(om[2]===1)lM*=1-w;}
}
this._lkM=lM;
if(AB(this._blL-this._blR)<.05&&E.blink)tgt.blink=MX(tgt.blink||0,(this._blL+this._blR)*.5);
else{if(E.blinkLeft)tgt.blinkLeft=MX(tgt.blinkLeft||0,this._blL);if(E.blinkRight)tgt.blinkRight=MX(tgt.blinkRight||0,this._blR);if(!E.blinkLeft&&!E.blinkRight&&E.blink)tgt.blink=MX(tgt.blink||0,(this._blL+this._blR)*.5);}
const vk=VMAP[this._lipV];if(vk&&this._lipO>.01)tgt[vk]=clamp(this._lipO,0,1);
for(const k of BKS){const tv=(tgt[k]||0)*bM;this._ec[k]=tv<.001?0:tv;}
for(const k of VOWS){const tv=(tgt[k]||0)*mM;this._ec[k]=tv<.001?0:tv;}
for(const p of this.prims)if(p.mps.length)p.w.fill(0);
for(const k in this._ec){const w=this._ec[k];if(w<=.001)continue;const bs=E[k];if(!bs)continue;for(const b of bs)for(const p of this.prims)if(p.mps.length&&b.i<p.mps.length&&((b.n>=0&&p.ni===b.n)||(b.m>=0&&p.mi===b.m)))p.w[b.i]=clamp(p.w[b.i]+w*b.w,0,1);}
const gl=this.gl,ABf=gl.ARRAY_BUFFER;
for(const p of this.prims){
if(!p.mps.length)continue;let dy=false;for(let i=0;i<p.w.length;i++)if(AB(p.w[i]-p.lw[i])>.002){dy=true;break;}
if(!dy)continue;p.lw.set(p.w);p.wp.set(p.bp);if(p.hnm)p.wn.set(p.bn);
for(let i=0;i<p.mps.length;i++){const w=p.w[i];if(w<=.001)continue;const m=p.mps[i];if(m.p)addDelta(p.wp,m.p,w);if(m.n&&p.hnm)addDelta(p.wn,m.n,w);}
gl.bindBuffer(ABf,p.pb);gl.bufferSubData(ABf,0,p.wp);if(p.hnm){gl.bindBuffer(ABf,p.nb);gl.bufferSubData(ABf,0,p.wn);}
}
}
setLipSync(v,o){this._lipV=String(v||"n").toLowerCase();this._lipO=clamp(Number(o)||0,0,1);}
setBlink(l,r){this._blL=clamp(Number(l)||0,0,1);this._blR=clamp(r===void 0?this._blL:(Number(r)||0),0,1);}
setEmotion(n){this._emo=String(n||"neutral").toLowerCase();}
setGaze(x,y){this._gx=clamp(Number(x)||0,-1,1);this._gy=clamp(Number(y)||0,-1,1);}
setViewOffset(x,y,z){this._vx=clamp(Number(x)||0,-2.5,2.5);this._vy=clamp(Number(y)||0,-2.5,2.5);this._vz=clamp(Number(z)||1,.5,2.8);}
render(dt){
if(this._disposed)return;
const g=this.gl,T=g.TEXTURE_2D,st=clamp(Number(dt)||.016,.001,.1),U=this._u;
this._t+=st;const ga=1-EX(-8*st);this._cgx+=(this._gx-this._cgx)*ga;this._cgy+=(this._gy-this._cgy)*ga;
g.viewport(0,0,this.canvas.width,this.canvas.height);g.clearColor(0,0,0,0);g.clear(g.COLOR_BUFFER_BIT|g.DEPTH_BUFFER_BIT);
if(!this._loaded)return;
this._updateExprs(st);this._updateXforms(true,st);this._updateSkins();
m4Persp(this._proj,30*Math.PI/180,this.canvas.width/MX(1,this.canvas.height),.05,50);
const pe=this._pe,pt=this._pt,dx=this._eye[0]-this._tgt[0],dy=this._eye[1]-this._tgt[1],dz=this._eye[2]-this._tgt[2],sc=(HY(dx,dy,dz)||1)*.45;
pt[0]=this._tgt[0]-this._vx*sc;pt[1]=this._tgt[1]+this._vy*sc;pt[2]=this._tgt[2];
pe[0]=pt[0]+dx/this._vz;pe[1]=pt[1]+dy/this._vz;pe[2]=pt[2]+dz/this._vz;
m4Look(this._view,pe,pt,[0,1,0]);m4Mul(this._vp,this._proj,this._view);
g.useProgram(this._prog);g.enable(g.DEPTH_TEST);g.depthFunc(g.LEQUAL);
g.enable(g.BLEND);g.blendFuncSeparate(g.ONE,g.ONE_MINUS_SRC_ALPHA,g.ONE,g.ONE_MINUS_SRC_ALPHA);
g.uniformMatrix4fv(U.u_vp,false,this._vp);g.uniform3f(U.u_ld,.35,.65,.68);g.uniform3fv(U.u_cp,pe);g.uniform1i(U.u_tex,0);g.uniform1i(U.u_jt,1);
for(const p of this.prims){
const m=p.mat;g.depthMask(m.am!=="BLEND");if(m.ds)g.disable(g.CULL_FACE);else{g.enable(g.CULL_FACE);g.cullFace(g.BACK);}
g.uniformMatrix4fv(U.u_m,false,this.nodes[p.ni].w);
const sk=p.si>=0?this.skins[p.si]:null;
g.uniform1i(U.u_sk,sk?1:0);g.uniform1i(U.u_jc,sk?sk.js.length:1);g.activeTexture(g.TEXTURE1);g.bindTexture(T,sk?sk.tex:this._dummyJ);
g.activeTexture(g.TEXTURE0);g.bindTexture(T,m.tex);
g.uniform4fv(U.u_bc,m.bc);g.uniform3fv(U.u_sc,m.sc);g.uniform3fv(U.u_rc,m.rc);g.uniform1f(U.u_tn,m.tn);g.uniform1f(U.u_sh,m.sh);g.uniform1f(U.u_ac,m.ac);g.uniform1i(U.u_mk,m.am==="MASK"?1:0);
g.bindVertexArray(p.vao);if(p.it)g.drawElements(g.TRIANGLES,p.cnt,p.it,0);else g.drawArrays(g.TRIANGLES,0,p.cnt);
}
g.bindVertexArray(null);g.depthMask(true);
}
dispose(opts){
if(this._disposed)return;this._disposed=true;const g=this.gl,T=g&&g.TEXTURE_2D;
if(g&&!(g.isContextLost&&g.isContextLost())){
g.bindVertexArray(null);g.useProgram(null);
for(const b of this._res.b)g.deleteBuffer(b);for(const v of this._res.v)g.deleteVertexArray(v);
for(const t of this._res.t)g.deleteTexture(t);for(const s of this._res.s)g.deleteShader(s);for(const p of this._res.p)g.deleteProgram(p);
g.activeTexture(g.TEXTURE1);g.bindTexture(T,null);g.activeTexture(g.TEXTURE0);g.bindTexture(T,null);
g.clearColor(0,0,0,0);g.clear(g.COLOR_BUFFER_BIT|g.DEPTH_BUFFER_BIT);
if(opts&&opts.loseContext){const l=g.getExtension("WEBGL_lose_context");if(l)l.loseContext();}
}
this._res={b:[],v:[],t:[],s:[],p:[]};this._rst();this.gl=null;
}
}
G.ReverieVrmLite={VERSION,GLB_MAGIC,parseGlb,readAccessor,VrmStageRenderer,_coeffCache:new Map()};
})(typeof window!=="undefined"?window:globalThis);
