import fs from "node:fs/promises";
import path from "node:path";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";

const read=(dir,name)=>fs.readFile(path.join(dir,name),"utf8").then(JSON.parse);
const key=(...parts)=>JSON.stringify(parts);
const scope=(row,day,detection)=>key(row.well,row.site_or_scope,day,detection);
const hash=value=>createHash("sha256").update(value).digest("hex");
const schedule=[8,12,16,20,25,29,32,36,39];
for(const spec of process.argv.slice(2)){
  const at=spec.indexOf("=");
  assert.ok(at>0);
  const result=spec.slice(0,at), truthFile=spec.slice(at+1);
  const [truthBytes, manifest, detail, links]=await Promise.all([
    fs.readFile(truthFile),read(result,"benchmark_manifest.json"),read(result,"result_rows.json"),read(result,"association_outcomes.json")
  ]);
  assert.equal(manifest.evidence_type,"SOFTWARE_FIXTURE_ONLY");
  assert.equal(manifest.inputs?.truth_sha256??manifest.truth_sha256,hash(truthBytes));
  const truth=JSON.parse(truthBytes);
  const labels=new Map(truth.labels.map(row=>[scope(row,row.day,row.detection_id),row.identity]));
  assert.equal(labels.size,truth.labels.length);
  const methods=Object.keys(manifest.totals);
  const actual=Object.fromEntries(methods.map(method=>[method,{correct:0,incorrect:0,identity_switches:0,proposed:0,cap:0}]));
  const deltas={affineAddedCorrect:0,affineAddedWrong:0,uncertaintyWithheldCorrect:0,uncertaintyWithheldWrong:0,
    temporalWithheldCorrect:0,temporalWithheldWrong:0};
  const neighborhood=Object.fromEntries(["C","C_PLUS"].map(m=>[m,{outsideDCorrect:0,outsideDWrong:0,
    discordantBothProposed:0,correctInsteadOfWrongD:0,wrongInsteadOfCorrectD:0}]));
  const diagnostics=new Map();
  const graphTargets=new Set();
  for(const row of links){
    if(!row.shared_qc)continue;
    assert.equal(schedule[schedule.indexOf(row.from_day)+1],row.to_day);
    const from=scope(row,row.from_day,row.from_detection);
    assert.ok(labels.has(from));
    const src=labels.get(from);
    const countLink=(arm)=>{
      assert.ok(arm.status==="PROPOSED");
      const to=scope(row,row.to_day,arm.target);
      assert.ok(labels.has(to),to);
      const dst=labels.get(to);
      return {right:src!==null&&src===dst,switch:src!==null&&dst!==null&&src!==dst&&arm.graph_status==="HYPOTHESIS_EDGE"};
    };
    for(const method of methods){
      const arm=row.arms[method];
      if(!arm)continue;
      const count=actual[method];
      if(arm.hypothesis_cap_reached)count.cap++;
      if(arm.status!=="PROPOSED")continue;
      const truth=countLink(arm);
      if(arm.graph_status==="HYPOTHESIS_EDGE"){
        const target=key(method,scope(row,row.to_day,arm.target));
        assert.ok(!graphTargets.has(target),"Duplicate graph target: "+target);
        graphTargets.add(target);
      }
      count[truth.right?"correct":"incorrect"]++;
      count.proposed++;
      count.identity_switches+=Number(truth.switch);
    }
    const a=row.arms.D_AFFINE_RESCUE, d=row.arms.D, c=row.arms.C_PLUS, u=row.arms.U, noTemporal=row.arms.C_PLUS_NO_TEMPORAL;
    if(a && d.status==="PROPOSED"){assert.equal(a.status,"PROPOSED");assert.equal(a.target,d.target);}
    if(u?.status==="PROPOSED"){assert.equal(c.status,"PROPOSED");assert.equal(c.target,u.target);}
    if(c?.status==="PROPOSED"){assert.equal(noTemporal.status,"PROPOSED");assert.equal(noTemporal.target,c.target);}
    if(a?.status==="PROPOSED" && d.status!=="PROPOSED")deltas[countLink(a).right?"affineAddedCorrect":"affineAddedWrong"]++;
    if(c?.status==="PROPOSED" && u?.status!=="PROPOSED")deltas[countLink(c).right?"uncertaintyWithheldCorrect":"uncertaintyWithheldWrong"]++;
    if(noTemporal?.status==="PROPOSED" && c?.status!=="PROPOSED")deltas[countLink(noTemporal).right?"temporalWithheldCorrect":"temporalWithheldWrong"]++;
    for(const [method,assessment] of Object.entries(neighborhood)){
      const arm=row.arms[method];
      if(arm?.status!=="PROPOSED")continue;
      const right=countLink(arm).right;
      if(d.status!=="PROPOSED")assessment[right?"outsideDCorrect":"outsideDWrong"]++;
      else if(d.target!==arm.target){
        assessment.discordantBothProposed++;
        const dRight=countLink(d).right;
        if(right&&!dRight)assessment.correctInsteadOfWrongD++;
        if(!right&&dRight)assessment.wrongInsteadOfCorrectD++;
      }
    }
  }
  for(const method of methods){
    const target=manifest.totals[method];
    if(target.correct==null)continue;
    for(const metric of ["correct","incorrect","proposed","identity_switches"]){
      assert.equal(actual[method][metric],target[metric],method+":"+metric);
    }
  }
  for(const row of detail.filter(row=>row.row_level==="transition")){
    const id=key(row.perturbation??row.difficulty,row.method);
    const v=diagnostics.get(id)??{correct:0,incorrect:0,missed:0,true_opportunities:0,abstained:0};
    for(const k of Object.keys(v))v[k]+=row[k]??0;
    diagnostics.set(id,v);
  }
  console.log(JSON.stringify({benchmark:manifest.benchmark_id,split:manifest.split,verified:actual,deltas,neighborhood,
    byPerturbation:Object.fromEntries(diagnostics)},null,2));
}
