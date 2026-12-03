// Fixed, credential-free Cargo feedback tool. The stdio process has no
// compiler or engine socket. Only the per-job offline sidecar runs Cargo.
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"regexp"
	"time"
)

const socket = "/arc-check/check.sock"

var rustCode = regexp.MustCompile(`^E[0-9]{4}$`)
var diagnostic = regexp.MustCompile(`^(cargo check passed|cargo check failed \[(E[0-9]{4} src/main\.rs:[0-9]{1,8}( E[0-9]{4} src/main\.rs:[0-9]{1,8}){0,3})?\])\n$`)

type object = map[string]any

func check() string {
	ctx, cancel := context.WithTimeout(context.Background(), 35*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "cargo", "--config", `source.crates-io.replace-with="vendor"`, "--config", `source.vendor.directory="/tmp/vendor"`, "check", "--offline", "--locked", "--message-format=json")
	cmd.Dir = "/work/snapshot"
	out, err := cmd.StdoutPipe()
	if err != nil {
		return "check unavailable"
	}
	if cmd.Start() != nil {
		return "check unavailable"
	}
	scan := bufio.NewScanner(io.LimitReader(out, 2<<20))
	scan.Buffer(make([]byte, 4096), 128<<10)
	diagnostics := []string{}
	for scan.Scan() {
		var event struct {
			Reason  string
			Message struct {
				Level string
				Code  *struct{ Code string }
				Spans []struct {
					File    string `json:"file_name"`
					Line    int    `json:"line_start"`
					Primary bool   `json:"is_primary"`
				}
			}
		}
		if json.Unmarshal(scan.Bytes(), &event) != nil || event.Reason != "compiler-message" || event.Message.Level != "error" || len(diagnostics) >= 4 {
			continue
		}
		if event.Message.Code == nil || !rustCode.MatchString(event.Message.Code.Code) {
			continue
		}
		for _, span := range event.Message.Spans {
			if span.Primary && span.File == "src/main.rs" && span.Line > 0 {
				diagnostics = append(diagnostics, fmt.Sprintf("%s src/main.rs:%d", event.Message.Code.Code, span.Line))
				break
			}
		}
	}
	out.Close()
	if err := cmd.Wait(); err == nil && scan.Err() == nil {
		return "cargo check passed"
	}
	return fmt.Sprintf("cargo check failed %v", diagnostics)
}

func serve() error {
	listener, err := net.Listen("unix", socket)
	if err != nil {
		return err
	}
	defer listener.Close()
	if err = os.Chmod(socket, 0666); err != nil {
		return err
	}
	for i := 0; i < 2; i++ {
		conn, err := listener.Accept()
		if err != nil {
			return err
		}
		conn.SetDeadline(time.Now().Add(40 * time.Second))
		var b [1]byte
		if _, err = io.ReadFull(conn, b[:]); err == nil && b[0] == 'C' {
			fmt.Fprintln(conn, check())
		}
		conn.Close()
	}
	return nil
}

func tool() {
	s := bufio.NewScanner(os.Stdin)
	s.Buffer(make([]byte, 4096), 32768)
	enc := json.NewEncoder(os.Stdout)
	for s.Scan() {
		var req struct {
			ID     json.RawMessage
			Method string
			Params struct {
				Name            string
				Arguments       json.RawMessage
				ProtocolVersion string
			}
		}
		if json.Unmarshal(s.Bytes(), &req) != nil || len(req.ID) == 0 {
			continue
		}
		response := object{"jsonrpc": "2.0", "id": req.ID}
		switch req.Method {
		case "initialize":
			response["result"] = object{"protocolVersion": req.Params.ProtocolVersion, "capabilities": object{"tools": object{}}, "serverInfo": object{"name": "arc-cargo", "version": "1"}}
		case "tools/list":
			response["result"] = object{"tools": []object{{"name": "cargo_check", "description": "Run the fixed offline Cargo check on the current workspace; at most two requests.", "inputSchema": object{"type": "object", "properties": object{}, "additionalProperties": false}}}}
		case "ping":
			response["result"] = object{}
		case "tools/call":
			if req.Params.Name != "cargo_check" || !(len(req.Params.Arguments) == 0 || bytes.Equal(bytes.TrimSpace(req.Params.Arguments), []byte("{}"))) {
				response["error"] = object{"code": -32602, "message": "fixed check takes no arguments"}
				break
			}
			msg := "check unavailable or limit reached"
			c, err := net.DialTimeout("unix", socket, time.Second)
			if err == nil {
				c.SetDeadline(time.Now().Add(40 * time.Second))
				fmt.Fprint(c, "C")
				v, e := io.ReadAll(io.LimitReader(c, 512))
				c.Close()
				if e == nil && diagnostic.Match(v) {
					msg = string(v)
				}
			}
			response["result"] = object{"content": []object{{"type": "text", "text": msg}}}
		default:
			response["error"] = object{"code": -32601, "message": "unsupported method"}
		}
		if enc.Encode(response) != nil {
			return
		}
	}
}
func main() {
	if len(os.Args) == 1 {
		tool()
		return
	}
	if len(os.Args) == 2 && os.Args[1] == "serve" && serve() == nil {
		return
	}
	os.Exit(1)
}
