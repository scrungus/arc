// Loopback-only synthetic provider. Paired requests must both arrive before
// either receives its patch. No user data or authorization is used.
package main
import("net/http";"strings";"encoding/json";"fmt";"io";"sync";"time")
type obj=map[string]any
func main(){
 var mu sync.Mutex
 seen:=map[string]bool{}
 http.HandleFunc("/",func(w http.ResponseWriter,r *http.Request){
 data,e:=io.ReadAll(http.MaxBytesReader(w,r.Body,1<<20));if e!=nil{http.Error(w,"limit",400);return}
 var p struct{Input []obj};if json.Unmarshal(data,&p)!=nil{http.Error(w,"schema",400);return}
 action:="";done:=false;src:=""
 for _,i:=range p.Input{if i["type"]=="custom_tool_call_output"{done=true};if i["role"]!="user"{continue}; b,_:=json.Marshal(i["content"]);var chunks []struct{Text string};json.Unmarshal(b,&chunks);for _,c:=range chunks{var task struct{Action string;Source string `json:"registered_source"`};if json.Unmarshal([]byte(c.Text),&task)==nil && task.Action!=""{action=task.Action;src=task.Source}}}
 peers:=map[string]string{"arity-primary":"arity-alternative","arity-alternative":"arity-primary","crate-lint":"resolve-arity","resolve-arity":"crate-lint"}
 if peers[action]==""{http.Error(w,"missing registered action",400);return}
 mu.Lock();seen[action]=true;mu.Unlock()
 for deadline:=time.Now().Add(55*time.Second);;{mu.Lock();ok:=seen[peers[action]];mu.Unlock();if ok{break};if time.Now().After(deadline){http.Error(w,"peer never arrived",409);return};time.Sleep(30*time.Millisecond)}
 var item obj
 if done{item=obj{"id":"m","type":"message","role":"assistant","content":[]obj{{"type":"output_text","text":"done"}}}}else{
 anchor:="fn main()->Result<()>{"
 guard:="    if std::env::args().count() != 2 { return Err(\""+action+"\".into()); }"
 lines:=" "+anchor+"\n+"+guard
 if action=="crate-lint"{lines="+#![forbid(unsafe_code)]\n "+strings.Split(src,"\n")[0]}
 if action=="resolve-arity"{v:=strings.Split(src,anchor+"\n");if len(v)!=2{http.Error(w,"base",400);return};lines="-"+strings.Split(v[1],"\n")[0]+"\n+"+guard}
 patch:="*** Begin Patch\n*** Update File: snapshot/src/main.rs\n@@\n"+lines+"\n*** End Patch"
 val,_:=json.Marshal(patch);item=obj{"id":"p","type":"custom_tool_call","namespace":"functions","name":"exec","call_id":"fixture_call","input":"text(await tools.apply_patch("+string(val)+"))"}}
 res:=obj{"id":"resp","status":"completed","output":[]obj{item},"usage":obj{"input_tokens":10,"output_tokens":2,"total_tokens":12}}
 w.Header().Set("Content-Type","text/event-stream")
 for _,ev:=range []obj{{"type":"response.created","response":obj{"id":"resp"}},{"type":"response.output_item.done","item":item,"output_index":0},{"type":"response.completed","response":res}}{d,_:=json.Marshal(ev);fmt.Fprintf(w,"data: %s\n\n",d)}
 });panic(http.ListenAndServe("127.0.0.1:8787",nil))
}
