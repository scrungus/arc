use super::*;
#[test]
fn retry_error_negative_and_reopen() -> Result<()> {
    let path=std::env::temp_dir().join(format!("jev-engine-{}.sqlite",std::process::id()));
    let tmp=path.to_str().unwrap();
    let mut db=open(tmp)?;
    execute(&mut db,&json!({"scope":"a","op":"upsert","id":"d","text":"x"}),|_| unreachable!())?;
    let q=json!({"scope":"a","op":"decide","id":"d","query":"claim","predicate":"supports"});
    assert!(execute(&mut db,&q,|_|Err("offline".into())).is_err());
    assert!(execute(&mut db,&q,|_|Ok(json!({"answer":null}))).is_err());
    let r=execute(&mut db,&q,|_|Ok(json!({"answer":{"type":"choice","choice":"no","probabilities":{"yes":0.02,"no":0.98}},"eval_ns":5})))?;
    assert_eq!(r["calls"],1);drop(db);
    let mut db=open(tmp)?;
    let r=execute(&mut db,&q,|_|unreachable!())?;
    assert_eq!(r["rows"][0]["answer"]["choice"],"no"); assert_eq!(r["hits"],1);
    db.execute_batch("BEGIN IMMEDIATE; DELETE FROM relations;")?;drop(db);
    let mut db=open(tmp)?;
    assert_eq!(execute(&mut db,&q,|_|unreachable!())?["hits"],1);
    drop(db);std::fs::remove_file(path)?;Ok(())
}
