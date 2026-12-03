use jev_engine::{execute,open,Result};
use std::io::{Read,Write};
use std::process::{Command,Stdio};
fn main()->Result<()>{
    let path=std::env::args().nth(1).ok_or("usage: jev-engine DATABASE < request.json")?;
    let mut raw=String::new();std::io::stdin().read_to_string(&mut raw)?;
    let request=serde_json::from_str(&raw)?;
    let result=execute(&mut open(&path)?,&request,|pair|{
        let mut p=Command::new("/usr/bin/python3").args(["-I","/code/engine_adapter.py"])
            .stdin(Stdio::piped()).stdout(Stdio::piped()).spawn()?;
        p.stdin.take().unwrap().write_all(&serde_json::to_vec(pair)?)?;
        let out=p.wait_with_output()?;if !out.status.success(){return Err("scorer failed".into())}
        Ok(serde_json::from_slice(&out.stdout)?)
    })?;
    println!("{}",result);Ok(())
}
