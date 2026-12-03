// Trusted PID 1 for the fixed synthetic worker. No child bytes reach its log.
package main

import (
 "bufio"
 "encoding/json"
 "fmt"
 "io"
 "os"
 "os/exec"
 "strconv"
 "strings"
 "syscall"
 "time"
)
type obj = map[string]any
func num(path string) *uint64 {
 b,e:=os.ReadFile(path); if e!=nil {return nil}; n,e:=strconv.ParseUint(strings.TrimSpace(string(b)),10,64); if e!=nil{return nil};return &n
}
func group(root string) (map[string]uint64,*uint64) {
 // Refuse a visible ancestor/global cgroup (including a host-wide aggregate).
 ids,e:=os.ReadFile(root+"/cgroup.procs");if e!=nil{return nil,nil}
 found:=false;for _,p:=range strings.Fields(string(ids)){if p==strconv.Itoa(os.Getpid()){found=true}}
 if !found{return nil,nil}
 b,_:=os.ReadFile(root+"/cpu.stat"); values:=map[string]uint64{}
 for _,l:=range strings.Split(string(b),"\n"){f:=strings.Fields(l);if len(f)==2 && (f[0]=="usage_usec"||f[0]=="throttled_usec"){v,e:=strconv.ParseUint(f[1],10,64);if e==nil{values[f[0]]=v}}}
 return values,num(root+"/memory.peak")
}
func delta(a,b map[string]uint64,k string) any {x,ok:=a[k];y,ok2:=b[k];if !ok||!ok2||y<x{return nil};return y-x}
func main(){
 cmd:=exec.Command("/bin/codex",os.Args[1:]...);cmd.Stderr=io.Discard
 stream,e:=cmd.StdoutPipe();if e!=nil{os.Exit(2)}
 start:=time.Now(); before,_:=group("/sys/fs/cgroup")
 if e=cmd.Start();e!=nil{os.Exit(3)}
 scan:=bufio.NewScanner(stream);scan.Buffer(make([]byte,4096),1<<20)
 events:=[]obj{};valid:=true
 for scan.Scan(){var item obj;if json.Unmarshal(scan.Bytes(),&item)!=nil{valid=false;continue}
 switch item["type"]{case "thread.started":events=append(events,obj{"type":"thread.started","thread_id":item["thread_id"]})
 case "turn.completed":events=append(events,obj{"type":"turn.completed","usage":item["usage"]})
 case "turn.started","turn.failed","error":events=append(events,obj{"type":item["type"]})}
 if len(events)>64{valid=false;events=nil}
 }
 if scan.Err()!=nil{valid=false;io.Copy(io.Discard,stream)}
 cmd.Wait();after,peak:=group("/sys/fs/cgroup");r:=cmd.ProcessState.SysUsage().(*syscall.Rusage)
 if !valid{events=nil}
 report:=obj{"version":1,"fixture":true,"operation":os.Getenv("ARC_OPERATION"),"pod_uid":os.Getenv("ARC_POD_UID"),"container":"worker","exit":cmd.ProcessState.ExitCode(),"events":events,
 "wall_usec":time.Since(start).Microseconds(),"container_cpu_usage_usec":delta(before,after,"usage_usec"),"container_cpu_throttled_usec":delta(before,after,"throttled_usec"),"container_lifetime_memory_peak_bytes":peak,
 "child_user_usec":r.Utime.Nano()/1000,"child_system_usec":r.Stime.Nano()/1000,"child_maxrss_kib":r.Maxrss}
 b,e:=json.Marshal(report);if e!=nil{os.Exit(4)};fmt.Println(string(b));if !cmd.ProcessState.Success(){os.Exit(1)}
}
