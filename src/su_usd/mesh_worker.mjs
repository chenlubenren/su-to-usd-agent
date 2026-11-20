// Persistent JSON-lines worker, meshoptimizer 1.3.0 WASM, project dependency.
// Request binary buffers: positions Float32 xyz, attributes Float32 interleaved,
// indices Uint32 triangles, optional locks Uint8. Returns surviving Uint32 indices.
import fs from 'node:fs';
import readline from 'node:readline';
import {MeshoptSimplifier} from 'meshoptimizer';
await MeshoptSimplifier.ready;
if (!MeshoptSimplifier.supported) throw new Error('meshoptimizer WASM unsupported');

function typedFile(file, Type) {
  const b=fs.readFileSync(file);
  if (b.byteLength % Type.BYTES_PER_ELEMENT) throw new Error('Misaligned binary buffer '+file);
  return new Type(b.buffer.slice(b.byteOffset,b.byteOffset+b.byteLength));
}
function run(r) {
  if(r.op==='ping')return {id:r.id,status:'ok',version:'meshoptimizer-1.3.0',method:'simplifyWithAttributes'};
  const pos=typedFile(r.positions_path,Float32Array);
  const attr=typedFile(r.attributes_path,Float32Array);
  const indices=typedFile(r.indices_path,Uint32Array);
  const ps=r.position_stride??3, as=r.attribute_stride??5;
  const weights=r.attribute_weights??[.1,.1,.1,1,1];
  const locks=r.locks_path?typedFile(r.locks_path,Uint8Array):null;
  if(pos.length%ps || attr.length%as || pos.length/ps!==attr.length/as)throw new Error('Vertex stride/count mismatch');
  if(indices.length%3)throw new Error('Indices must contain triangles');
  if(locks && locks.length!==pos.length/ps)throw new Error('Lock count mismatch');
  if(weights.length>as)throw new Error('Too many attribute weights');
  let target=r.target_index_count??Math.floor(indices.length*(r.ratio??.5)/3)*3;
  target=Math.max(3,Math.min(indices.length,Math.floor(target/3)*3));
  const flags=r.flags??['LockBorder','ErrorAbsolute'];
  const error=r.target_error??.001;
  const t=performance.now();
  const [result,resultError]=MeshoptSimplifier.simplifyWithAttributes(indices,pos,ps,attr,as,weights,locks,target,error,flags);
  fs.writeFileSync(r.output_path,Buffer.from(result.buffer,result.byteOffset,result.byteLength));
  return {id:r.id,status:'ok',input_indices:indices.length,output_indices:result.length,
    input_triangles:indices.length/3,output_triangles:result.length/3,error:resultError,
    error_absolute:flags.includes('ErrorAbsolute'),milliseconds:performance.now()-t,output_path:r.output_path};
}
const input=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
for await(const line of input) {
  if(!line.trim())continue;
  let request;
  try {request=JSON.parse(line);process.stdout.write(JSON.stringify(run(request))+'\n');}
  catch(e){process.stdout.write(JSON.stringify({id:request?.id,status:'error',error:String(e.stack??e)})+'\n');}
}
