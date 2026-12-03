use rusqlite::{params, Connection, TransactionBehavior};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{error::Error, time::{Duration,Instant}};

pub type Result<T> = std::result::Result<T,Box<dyn Error>>;
pub const MODEL: &str = "dd4bf88aa50bebb02e7a26fbebed14682befd037e3e89789ee22b9793f82d226";
fn field<'a>(v:&'a Value,k:&str)->Result<&'a str>{
    v[k].as_str().filter(|s| !s.is_empty()).ok_or_else(||format!("missing {k}").into())
}
fn bound(v:&Value,k:&str,default:usize)->Result<usize>{
    match v.get(k){None=>Ok(default),Some(n)=>n.as_u64().filter(|n|*n>0 && *n<=10000)
        .map(|x|x as usize).ok_or_else(||format!("invalid {k}").into())}
}
pub fn open(path:&str)->Result<Connection>{
    let db=Connection::open(path)?;
    db.busy_timeout(Duration::from_secs(60))?;
    db.execute_batch("PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;
      CREATE TABLE IF NOT EXISTS docs(row INTEGER PRIMARY KEY,scope TEXT NOT NULL,id TEXT NOT NULL,body TEXT NOT NULL,tag TEXT NOT NULL,UNIQUE(scope,id));
      CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(body);
      CREATE TABLE IF NOT EXISTS relations(scope TEXT NOT NULL,k TEXT NOT NULL,doc INTEGER REFERENCES docs(row) ON DELETE CASCADE,answer TEXT NOT NULL,PRIMARY KEY(scope,k));
      CREATE INDEX IF NOT EXISTS by_doc ON relations(doc);")?;
    Ok(db)
}
pub fn execute(db:&mut Connection,req:&Value,mut infer:impl FnMut(&Value)->Result<Value>)->Result<Value>{
    let scope=field(req,"scope")?;let cmd=field(req,"op")?;let clock=Instant::now();
    let tx=db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    let result=match cmd {
        "upsert"|"delete"=>{
            let id=field(req,"id")?;
            let old:Option<(i64,String)>=tx.query_row("SELECT row,body FROM docs WHERE scope=? AND id=?",params![scope,id],|r|Ok((r.get(0)?,r.get(1)?))).map(Some).or_else(|e|if e==rusqlite::Error::QueryReturnedNoRows{Ok(None)}else{Err(e)})?;
            if cmd=="delete"{
                if let Some((row,_))=old {tx.execute("DELETE FROM terms WHERE rowid=?",[row])?;tx.execute("DELETE FROM docs WHERE row=?",[row])?;}
            }else{
                let body=field(req,"text")?;let tag=req["tag"].as_str().unwrap_or("");
                let row:i64=tx.query_row("INSERT INTO docs(scope,id,body,tag) VALUES(?,?,?,?) ON CONFLICT(scope,id) DO UPDATE SET body=excluded.body,tag=excluded.tag RETURNING row",params![scope,id,body,tag],|r|r.get(0))?;
                if old.as_ref().map(|x|x.1.as_str())!=Some(body){
                    tx.execute("DELETE FROM relations WHERE doc=?",[row])?;
                    tx.execute("DELETE FROM terms WHERE rowid=?",[row])?;
                    tx.execute("INSERT INTO terms(rowid,body) VALUES(?,?)",params![row,body])?;
                }
            }json!({"ok":true})
        }
        "purge"=>json!({"purged":tx.execute("DELETE FROM relations WHERE scope=?",[scope])?}),
        "stats"=>json!({"relations":tx.query_row("SELECT count(*) FROM relations WHERE scope=?",[scope],|r|r.get::<_,i64>(0))?,
            "documents":tx.query_row("SELECT count(*) FROM docs WHERE scope=?",[scope],|r|r.get::<_,i64>(0))?}),
        "export"=>{
            let mut stmt=tx.prepare("SELECT k,answer FROM relations WHERE scope=? ORDER BY k")?;
            let mut out=vec![];for x in stmt.query_map([scope],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?)))?{let(k,a)=x?;out.push(json!({"key":k,"answer":serde_json::from_str::<Value>(&a)?}));}json!({"scope":scope,"relations":out})
        }
        "search"|"decide"|"explain"=>{
            let query=field(req,"query")?;let predicate=field(req,"predicate")?;
            let tag=req["tag"].as_str();let mode=req["mode"].as_str().unwrap_or("exhaustive");
            let id=if cmd=="search"{None}else{Some(field(req,"id")?)};
            let docs:Vec<(i64,String,String)>={
                let read=|r:&rusqlite::Row|Ok((r.get(0)?,r.get(1)?,r.get(2)?));
                if mode=="bm25" && id.is_none(){
                    let n=bound(req,"candidate_budget",0)?;if n==0{return Err("candidate_budget required".into())}
                    let terms=query.split(|c:char|!c.is_alphanumeric()).filter(|s|!s.is_empty()).map(|s|format!("\"{s}\"")).collect::<Vec<_>>().join(" OR ");
                    if terms.is_empty(){vec![]}else{
                        tx.execute_batch("CREATE VIRTUAL TABLE IF NOT EXISTS temp.scoped_terms USING fts5(body); DELETE FROM scoped_terms;")?;
                        tx.execute("INSERT INTO scoped_terms(rowid,body) SELECT row,body FROM docs WHERE scope=? AND (? IS NULL OR tag=?)",params![scope,tag,tag])?;
                        let mut s=tx.prepare("SELECT d.row,d.id,d.body FROM scoped_terms JOIN docs d ON d.row=scoped_terms.rowid WHERE scoped_terms MATCH ? ORDER BY bm25(scoped_terms),d.id LIMIT ?")?;
                        let rows=s.query_map(params![terms,n],read)?.collect::<rusqlite::Result<_>>()?;rows}
                }else{
                    if mode!="exhaustive"{return Err("invalid mode".into())}
                    let mut s=tx.prepare("SELECT row,id,body FROM docs WHERE scope=? AND (? IS NULL OR tag=?) AND (? IS NULL OR id=?) ORDER BY id")?;
                    let rows=s.query_map(params![scope,tag,tag,id,id],read)?.collect::<rusqlite::Result<_>>()?;rows
                }
            };
            if id.is_some() && docs.is_empty(){return Err("unknown document".into())}
            let mut out=vec![];let mut calls=0;let mut backend=0u64;let mut hits=0;
            let candidate_ids:Vec<_>=docs.iter().map(|(_,id,_)|id.clone()).collect();
            let n=docs.len();let k=bound(req,"top_k",n.max(1))?;
            for (row,id,text) in docs{
                let pair=json!({"left":query,"right":text,"predicate":predicate,"context":req["context"],"model":MODEL,"schema":"choice-v1"});
                let key=format!("{:x}",Sha256::digest(serde_json::to_vec(&json!([scope,pair]))?));
                let bypass=req["bypass"].as_bool().unwrap_or(false);
                let saved=if bypass{None}else{tx.query_row("SELECT answer FROM relations WHERE scope=? AND k=?",params![scope,key],|r|r.get::<_,String>(0)).map(Some).or_else(|e|if e==rusqlite::Error::QueryReturnedNoRows{Ok(None)}else{Err(e)})?};
                if cmd=="explain"{out.push(json!({"id":id,"key":key,"cached":saved.is_some()}));continue;}
                let a:Value=if let Some(cached)=saved{hits+=1;serde_json::from_str(&cached)?}else{
                    let v=infer(&pair)?;let a=&v["answer"];let p=&a["probabilities"];
                    if a["type"]!="choice" || !matches!(a["choice"].as_str(),Some("yes"|"no")) || p.as_object().map(|x|x.len())!=Some(2) ||
                        ["yes","no"].iter().any(|k|!p[*k].as_f64().is_some_and(|x|(0.0..=1.0).contains(&x))) {return Err("invalid scorer answer".into())}
                    backend+=v["eval_ns"].as_u64().ok_or("missing eval time")?;calls+=1;
                    if !bypass{tx.execute("INSERT INTO relations VALUES(?,?,?,?)",params![scope,key,row,a.to_string()])?;}a.clone()
                };out.push(json!({"id":id,"answer":a}));
            }
            if cmd!="explain"{out.sort_by(|a,b|b["answer"]["probabilities"]["yes"].as_f64().partial_cmp(&a["answer"]["probabilities"]["yes"].as_f64()).unwrap().then_with(||a["id"].as_str().cmp(&b["id"].as_str())));}
            out.truncate(k);json!({"rows":out,"candidate_ids":candidate_ids,"mode":mode,"evaluated":n,"hits":hits,"calls":calls,"backend_eval_ns":backend,"elapsed_ns":clock.elapsed().as_nanos() as u64})
        }
        _=>return Err("unknown operation".into())
    };tx.commit()?;Ok(result)
}

#[cfg(test)]
mod tests;
