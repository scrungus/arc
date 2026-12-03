"""Loopback-only scripted Responses peer. Never opens a provider connection."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

class Issuer(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_POST(self):
        n=int(self.headers.get("Content-Length",0))
        if self.path!="/v1/responses" or not 0<n<=1000000 or self.server.i>=3:
            self.send_error(400);return
        body=self.rfile.read(n)
        i=self.server.i
        if i and (b"edited" if i==1 else b"checked") not in body:
            self.send_error(409);return
        self.server.i+=1
        if i<2:
            name=["arc_fixture_edit","arc_fixture_check"][i]
            item=dict(type="function_call",name=name,arguments="{}",id="c"+str(i),call_id="call_"+str(i))
        else: item=dict(type="message",id="m",role="assistant",content=[dict(type="output_text",text="done")])
        response=dict(id="resp"+str(i),status="completed",output=[item],usage=dict(input_tokens=10,output_tokens=2,total_tokens=12))
        events=[dict(type="response.created",response={"id":response["id"]}),dict(type="response.output_item.done",item=item,output_index=0),dict(type="response.completed",response=response)]
        wire="".join("data: "+json.dumps(e)+"\n\n" for e in events).encode()
        self.send_response(200);self.send_header("Content-Type","text/event-stream");self.send_header("Content-Length",str(len(wire)));self.end_headers();self.wfile.write(wire)
        if i==2: print('{"responses":3,"input":30,"output":6}',flush=True)
s=HTTPServer(("127.0.0.1",8787),Issuer);s.i=0;s.serve_forever()
