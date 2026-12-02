using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

// Native desktop shell for Fabula. Derived from the pinned upstream source
// d91c980 desktop/ChatWeave.cs (see coordination/native-shell-evidence/).
//
// Workbench adaptations for contract V1.2:
//   * ordered component exit: POST /api/admin/components/exit/prepare -> /exit,
//     one fresh preview when the confirmation token is stale (409);
//   * shell-owned receipts: data/desktop-shell-state.json (generation, last
//     exit, runtime revision) and data/desktop-shell-exit.json (backend_exited,
//     coordinator_state, verified);
//   * --recover reads the persisted emergency/pause/dispatch state and never
//     clears it;
//   * the single-instance mutex stays folder+connect scoped, not machine-wide.
static class Program {
    internal static string Root = AppDomain.CurrentDomain.BaseDirectory;
    internal static string Connect = "";
    internal static bool Background = false;
    internal static bool Recover = false;
    internal static uint ActivateMessage;
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern uint RegisterWindowMessage(string name);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr hwnd,uint msg,IntPtr w,IntPtr l);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    [STAThread] static void Main(string[] args) {
        Application.EnableVisualStyles(); Application.SetCompatibleTextRenderingDefault(false);
        SetProcessDPIAware();
        try {
            if(File.Exists(Path.Combine(Root,".tmp","upgrade.lock")))
                throw new Exception("程序正在升级，或上次升级意外中断。请先检查 reports/private/upgrades 中的备份记录和 doc/UPGRADE.md，再启动。");
            ParseArguments(args);
            string id;
            using(var sha=SHA256.Create())id=BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(Root.ToLowerInvariant()+Connect))).Replace("-","").Substring(0,24);
            ActivateMessage=RegisterWindowMessage("ChatWeave.Activate."+id);
            bool created;
            // Scope: this installation folder plus the connect target. Two copies
            // in different folders (or a different --connect URL) intentionally
            // get different names; this is not a machine-wide exclusive lock.
            using(var mutex=new Mutex(true,"Local\\ChatWeave."+id,out created)) {
                if(!created){PostMessage(new IntPtr(0xffff),ActivateMessage,IntPtr.Zero,IntPtr.Zero);return;}
                Application.Run(new DesktopWindow(id));
            }
        } catch(Exception e) {MessageBox.Show("Fabula 未能启动。\n\n"+e.Message+"\n\n请完整解压文件夹，再运行 Fabula.exe。","Fabula",MessageBoxButtons.OK,MessageBoxIcon.Information);}
    }
    static void ParseArguments(string[] args) {
        for(int i=0;i<args.Length;i++) {
            string value=args[i];
            if(value=="--background"){Background=true;continue;}
            if(value=="--recover"){Recover=true;continue;}
            if(value=="--connect") {
                if(i+1>=args.Length)throw new Exception("无法识别启动参数。");
                string target=args[++i];
                Uri uri;
                if(!Uri.TryCreate(target,UriKind.Absolute,out uri) || uri.Scheme!="http" || uri.Host!="127.0.0.1" || uri.AbsolutePath!="/" || uri.Query!="" || uri.UserInfo!="" || uri.Fragment!="")
                    throw new Exception("审阅连接仅允许本机 http://127.0.0.1:端口。");
                Connect=uri.GetLeftPart(UriPartial.Authority);
                continue;
            }
            throw new Exception("无法识别启动参数。");
        }
    }
}

sealed class ShellReply {
    public bool Ok;
    public int Status;
    public string Error = "";
    public string Code = "";
    public Dictionary<string,object> Body;
}

sealed class DesktopWindow:Form {
    readonly WebView2 view=new WebView2();
    readonly PictureBox logo=new PictureBox();
    readonly Label title=new Label(),hint=new Label();
    readonly System.Windows.Forms.Timer health=new System.Windows.Forms.Timer();
    readonly JavaScriptSerializer json=new JavaScriptSerializer();
    readonly NotifyIcon tray=new NotifyIcon();
    readonly string mutexId;
    readonly object logLock=new object();
    Process backend;
    Job owner;
    string service="",token="",ready="";
    bool closing=false,loaded=false,exitRequested=false,closePending=false,trayNotice=false,cleaned=false,healthChecking=false;
    int generation;
    string startedAt="";
    public DesktopWindow(string id) {
        mutexId=id;
        Text="Fabula";StartPosition=FormStartPosition.CenterScreen;
        using(var graphics=CreateGraphics()) {
            double scale=graphics.DpiX/96.0;var screen=Screen.FromControl(this).WorkingArea;
            ClientSize=new Size((int)Math.Min(1320*scale,screen.Width*.90),(int)Math.Min(860*scale,screen.Height*.88));
        }
        MinimumSize=new Size(900,650);
        BackColor=Color.FromArgb(250,249,245);Font=new Font("Segoe UI",10);
        Icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        tray.Icon=Icon;tray.Text="Fabula · 本机资料服务";
        var menu=new ContextMenuStrip();
        menu.Items.Add("打开 Fabula",null,delegate{ShowWindow();});
        if(Program.Connect=="") {
            var startup=new ToolStripMenuItem("开机启动（当前文件夹）");startup.CheckOnClick=true;
            string startupCmd=StartupCommand();
            bool hasStartup=false;
            try {
                using(var key=Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run",true)) {
                    if(key!=null) {
                        string fabulaVal=key.GetValue("Fabula","") as string ?? "";
                        string legacyVal=key.GetValue("Tulpa","") as string ?? "";
                        if(fabulaVal==startupCmd) {
                            hasStartup=true;
                            if(legacyVal!="")key.DeleteValue("Tulpa",false);
                        } else if(legacyVal==startupCmd) {
                            key.SetValue("Fabula",startupCmd);
                            key.DeleteValue("Tulpa",false);
                            hasStartup=true;
                        }
                    }
                }
            } catch {
                try {
                    using(var key=Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run"))
                        hasStartup=key!=null && ((key.GetValue("Fabula","") as string ?? "")==startupCmd || (key.GetValue("Tulpa","") as string ?? "")==startupCmd);
                } catch {}
            }
            startup.Checked=hasStartup;
            startup.Click+=delegate {
                try {using(var key=Registry.CurrentUser.CreateSubKey(@"Software\Microsoft\Windows\CurrentVersion\Run")) {
                    string cmd=StartupCommand();
                    if(startup.Checked) {
                        key.SetValue("Fabula",cmd);
                        key.DeleteValue("Tulpa",false);
                    } else {
                        if((key.GetValue("Fabula","") as string ?? "")==cmd)key.DeleteValue("Fabula",false);
                        if((key.GetValue("Tulpa","") as string ?? "")==cmd)key.DeleteValue("Tulpa",false);
                    }
                }}catch {startup.Checked=!startup.Checked;MessageBox.Show(this,"无法保存开机启动设置。","Fabula");}
            };
            menu.Items.Add(startup);
        }
        menu.Items.Add("彻底退出",null,delegate{exitRequested=true;Close();});
        tray.ContextMenuStrip=menu;tray.DoubleClick+=delegate{ShowWindow();};tray.Visible=true;
        using(var stream=typeof(DesktopWindow).Assembly.GetManifestResourceStream("Fabula.Logo.png")??typeof(DesktopWindow).Assembly.GetManifestResourceStream("Tulpa.Logo.png"))
            if(stream!=null)using(var image=Image.FromStream(stream))logo.Image=new Bitmap(image);
        logo.Size=new Size(96,96);logo.SizeMode=PictureBoxSizeMode.Zoom;logo.BackColor=Color.Transparent;
        title.Text="Fabula";title.Font=new Font("Segoe UI",30,FontStyle.Bold);title.ForeColor=Color.FromArgb(23,23,20);title.AutoSize=true;
        hint.Text="正在展开你的通信工作空间…";hint.AutoSize=true;hint.ForeColor=Color.FromArgb(115,114,108);
        Controls.Add(logo);Controls.Add(title);Controls.Add(hint);Resize+=delegate{CenterSplash();};CenterSplash();
        Shown+=async delegate{await Start();};FormClosing+=OnClosing;
        health.Interval=4000;health.Tick+=async delegate {
            if(healthChecking)return;
            healthChecking=true;
            try {
                if(closing||IsDisposed)return;
                var proc=backend;
                if(loaded&&proc!=null&&IsBackendExited()){
                    health.Stop();
                    ShowWindow();
                    tray.Text="Fabula · 本机服务已停止";
                    MessageBox.Show(this,"本机服务已停止。已保存的记录保留，请退出并重新打开 Fabula。","Fabula",MessageBoxButtons.OK,MessageBoxIcon.Information);
                } else if(loaded&&proc!=null&&!closePending&&!exitRequested){
                    var requested=await Task.Run(delegate{return Request("GET","/api/desktop/exit-request",null,2000);});
                    if(!closing&&!IsDisposed&&requested.Ok&&Flag(requested.Body,"requested")){exitRequested=true;Close();}
                }
            } catch {} finally {
                healthChecking=false;
                if(closing)Cleanup();
            }
        };
    }
    void CenterSplash(){logo.Left=(ClientSize.Width-logo.Width)/2;logo.Top=ClientSize.Height/2-175;title.Left=(ClientSize.Width-title.Width)/2;title.Top=ClientSize.Height/2-55;hint.Left=(ClientSize.Width-hint.Width)/2;hint.Top=ClientSize.Height/2+15;}
    string StartupCommand(){return "\""+Application.ExecutablePath+"\" --background";}
    void ShowWindow(){Show();ShowInTaskbar=true;if(WindowState==FormWindowState.Minimized)WindowState=FormWindowState.Normal;Activate();}
    void HideToTray(){Hide();if(!trayNotice){trayNotice=true;tray.ShowBalloonTip(4000,"Fabula 仍在运行","MCP 和实时读取继续运行。双击托盘图标打开，右键可彻底退出。",ToolTipIcon.Info);}}
    void ApplyThemeIcon(string theme) {
        if(theme!="claude")return;
        string path=Path.Combine(Program.Root,"web","claude-icon.ico");
        try {
            using(var input=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.Read))
            using(var icon=new Icon(input)) {
                Icon previous=Icon;
                Icon=(Icon)icon.Clone();tray.Icon=Icon;
                if(previous!=null)previous.Dispose();
            }
        } catch(IOException) {} catch(ArgumentException) {}
    }
    protected override void WndProc(ref Message m){if(m.Msg==Program.ActivateMessage)ShowWindow();base.WndProc(ref m);}
    object GetJson(string path){var req=(HttpWebRequest)WebRequest.Create(service+path);req.Proxy=null;req.Timeout=2000;using(var r=req.GetResponse())using(var sr=new StreamReader(r.GetResponseStream(),Encoding.UTF8))return json.DeserializeObject(sr.ReadToEnd());}
    bool IsBackendExited(){if(backend==null)return true;try{return backend.HasExited;}catch{return true;}}
    void RotateServiceLog(){
        try{
            string log=Path.Combine(Program.Root,".tmp","desktop-service.log");
            string prev=Path.Combine(Program.Root,".tmp","desktop-service.prev.log");
            if(File.Exists(log)&&new FileInfo(log).Length>524288){
                if(File.Exists(prev))File.Delete(prev);
                File.Move(log,prev);
                File.WriteAllText(log,"",new UTF8Encoding(false));
            }
        }catch{}
    }
    string FormatWebView2Error(Exception ex,string dataDir){
        string msg=ex!=null&&ex.Message!=null?ex.Message:"";
        string lower=msg.ToLowerInvariant();
        int hr=ex!=null?Marshal.GetHRForException(ex):0;
        if(ex is WebView2RuntimeNotFoundException || ex is DllNotFoundException || hr==unchecked((int)0x80070002) || lower.Contains("couldn't find") || lower.Contains("webview2 runtime")){
            return "未检测到可用的 Microsoft Edge WebView2 运行组件（随包目录 _internal\\WebView2 与系统运行环境均不可用）。\n\n请安装 Microsoft 官方 WebView2 Evergreen Runtime 后重新打开 Fabula：\nhttps://developer.microsoft.com/microsoft-edge/webview2/";
        }
        if(ex is UnauthorizedAccessException || ex is IOException || hr==unchecked((int)0x80070005) || hr==unchecked((int)0x80070020) || hr==unchecked((int)0x800700AA) || hr==unchecked((int)0x8007139F) || lower.Contains("user data") || lower.Contains("access") || lower.Contains("lock") || lower.Contains("denied")){
            return "内置浏览器数据目录被占用或无写入权限：\n"+dataDir+"\n\n请确认没有残留的 Fabula 或 WebView2 进程占用该目录，或检查文件夹权限与安全软件拦截后重试。";
        }
        return "内置界面组件 WebView2 初始化失败："+msg+"\n\n可尝试重启 Fabula，或重新安装 Microsoft Edge WebView2 Runtime：\nhttps://developer.microsoft.com/microsoft-edge/webview2/";
    }
    bool HandleWebView2Failure(Exception ex,string dataDir){
        try{if(Controls.Contains(view))Controls.Remove(view);}catch{}
        string detail=FormatWebView2Error(ex,dataDir);
        if(!String.IsNullOrEmpty(service)){
            DialogResult choice=MessageBox.Show(this,detail+"\n\n本机服务已启动，是否改用系统默认浏览器打开 Fabula 作为应急使用？\n（选择“是”将在默认浏览器中打开，并在托盘保持服务运行；选择“否”将退出。）","Fabula 界面组件提示",MessageBoxButtons.YesNo,MessageBoxIcon.Warning);
            if(choice==DialogResult.Yes){
                try{Process.Start(new ProcessStartInfo(service+"/?desktop=1"){UseShellExecute=true});}
                catch(Exception openEx){MessageBox.Show(this,"无法自动打开默认浏览器："+openEx.Message+"\n\n请手动访问："+service+"/?desktop=1","Fabula",MessageBoxButtons.OK,MessageBoxIcon.Information);}
                hint.Text="已在默认浏览器打开："+service;CenterSplash();
                tray.Text="Fabula · 浏览器应急模式";
                return true;
            }
        } else {
            MessageBox.Show(this,detail,"Fabula 界面组件提示",MessageBoxButtons.OK,MessageBoxIcon.Warning);
        }
        return false;
    }

    static string Str(Dictionary<string,object> value,string key){
        if(value==null||!value.ContainsKey(key)||value[key]==null)return "";
        return Convert.ToString(value[key]);
    }
    static bool Flag(Dictionary<string,object> value,string key){
        if(value==null||!value.ContainsKey(key)||value[key]==null)return false;
        try{return Convert.ToBoolean(value[key]);}catch{return false;}
    }
    string ShellStatePath(){return Path.Combine(Program.Root,"data","desktop-shell-state.json");}
    string ShellExitPath(){return Path.Combine(Program.Root,"data","desktop-shell-exit.json");}
    string ExitReportPath(){return Path.Combine(Program.Root,"data","component-exit-report.json");}

    Dictionary<string,object> ReadJson(string path){
        try{
            if(!File.Exists(path))return null;
            return (Dictionary<string,object>)json.DeserializeObject(File.ReadAllText(path,Encoding.UTF8));
        }catch{return null;}
    }
    void WriteJson(string path,object value){
        try{
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            string temp=path+".tmp-"+Guid.NewGuid().ToString("N");
            File.WriteAllText(temp,json.Serialize(value),new UTF8Encoding(false));
            try{File.Replace(temp,path,null);}
            catch{
                if(File.Exists(path))File.Delete(path);
                File.Move(temp,path);
            }
        }catch{}
    }

    // Shared request helper: JSON body, local UI header, no proxy, bounded
    // timeouts. A non-2xx response is parsed, never reported as success.
    ShellReply Request(string method,string path,string payload,int timeout){
        var reply=new ShellReply();
        if(String.IsNullOrEmpty(service)){reply.Error="桌面服务尚未就绪。";return reply;}
        try{
            var req=(HttpWebRequest)WebRequest.Create(service+path);
            req.Proxy=null;req.Method=method;req.Timeout=timeout;req.ReadWriteTimeout=timeout;
            req.ContentType="application/json";req.Headers["X-ChatWeave-UI"]="1";
            req.UserAgent="FabulaShell/1.2";
            if(payload!=null){
                byte[] raw=Encoding.UTF8.GetBytes(payload);
                req.ContentLength=raw.Length;
                using(var stream=req.GetRequestStream())stream.Write(raw,0,raw.Length);
            }
            using(var response=(HttpWebResponse)req.GetResponse())
            using(var reader=new StreamReader(response.GetResponseStream(),Encoding.UTF8)){
                reply.Ok=true;reply.Status=(int)response.StatusCode;
                try{reply.Body=(Dictionary<string,object>)json.DeserializeObject(reader.ReadToEnd());}
                catch{reply.Body=new Dictionary<string,object>();}
            }
        }catch(WebException exc){
            var response=exc.Response as HttpWebResponse;
            if(response!=null){
                reply.Status=(int)response.StatusCode;
                try{using(var reader=new StreamReader(response.GetResponseStream(),Encoding.UTF8))reply.Body=(Dictionary<string,object>)json.DeserializeObject(reader.ReadToEnd());}
                catch{reply.Body=new Dictionary<string,object>();}
            }
            reply.Error=exc.Message;
        }catch(Exception exc){reply.Error=exc.Message;}
        if(reply.Body!=null&&reply.Body.ContainsKey("error_code"))reply.Code=Str(reply.Body,"error_code");
        return reply;
    }

    Dictionary<string,object> RuntimeSnapshot(){
        var reply=Request("GET","/api/admin/runtime/unified",null,4000);
        if(!reply.Ok||reply.Body==null)return new Dictionary<string,object>{{"available",false},{"error",reply.Error},{"status",reply.Status}};
        var dispatch=reply.Body.ContainsKey("dispatch")?reply.Body["dispatch"] as Dictionary<string,object>:null;
        var emergency=reply.Body.ContainsKey("emergency")?reply.Body["emergency"] as Dictionary<string,object>:null;
        var exit=reply.Body.ContainsKey("exit")?reply.Body["exit"] as Dictionary<string,object>:null;
        var blockers=reply.Body.ContainsKey("blockers")?reply.Body["blockers"] as object[]:null;
        var codes=new List<string>();
        if(blockers!=null)foreach(var item in blockers){var entry=item as Dictionary<string,object>;if(entry!=null)codes.Add(Str(entry,"code"));}
        Dictionary<string,object> admission=null;
        if(dispatch!=null&&dispatch.ContainsKey("admission"))admission=dispatch["admission"] as Dictionary<string,object>;
        return new Dictionary<string,object>{
            {"available",true},{"status",reply.Status},
            {"contract",Str(reply.Body,"contract_version")},
            {"revision",reply.Body.ContainsKey("revision")?reply.Body["revision"]:0},
            {"emergency",emergency!=null&&Flag(emergency,"engaged")},
            {"blockers",codes.ToArray()},
            {"paused",codes.Contains("paused")},
            {"dispatch",dispatch==null?null:new Dictionary<string,object>{
                {"transmitting",dispatch.ContainsKey("transmitting")?dispatch["transmitting"]:0},
                {"permits_open",dispatch.ContainsKey("permits_open")?dispatch["permits_open"]:0},
                {"unknown",dispatch.ContainsKey("unknown")?dispatch["unknown"]:0},
                {"real_transport",Flag(dispatch,"real_transport")},
                {"admission_required",admission!=null&&Flag(admission,"required")}}},
            {"exit_tracked",exit!=null&&Flag(exit,"tracked")},
            {"exit_phase",exit==null?"idle":Str(exit,"phase")}
        };
    }

    // Generation and previous receipts are written before the backend starts so
    // a failed launch still leaves an auditable trail.
    void BeginShellState(){
        Directory.CreateDirectory(Path.Combine(Program.Root,"data"));
        var previous=ReadJson(ShellStatePath());
        int previousGeneration=0;
        if(previous!=null)int.TryParse(Str(previous,"generation"),out previousGeneration);
        generation=previousGeneration+1;
        startedAt=DateTime.UtcNow.ToString("o");
        var exit=ReadJson(ShellExitPath());
        var report=ReadJson(ExitReportPath());
        var state=new Dictionary<string,object>{
            {"schema",1},{"written_by","Fabula.exe (native shell)"},
            {"generation",generation},{"previous_generation",previousGeneration},
            {"started_at",startedAt},{"pid",Process.GetCurrentProcess().Id},
            {"mode",Program.Connect==""?"owned":"connect"},{"connect",Program.Connect},
            {"root",Program.Root},{"phase","launching"},
            {"mutex",new Dictionary<string,object>{
                {"name","Local\\ChatWeave."+mutexId},
                {"scope","installation-folder+connect"},
                {"machine_wide",false}}},
            {"recover",new Dictionary<string,object>{
                {"requested",Program.Recover},
                {"cleared_emergency",false},{"cleared_pause",false},
                {"replayed_candidates",false},
                {"last_exit",exit==null?null:new Dictionary<string,object>{
                    {"written_at",Str(exit,"written_at")},
                    {"mode",Str(exit,"mode")},
                    {"verified",Flag(exit,"verified")},
                    {"backend_exited",exit.ContainsKey("backend_exited")?exit["backend_exited"]:null},
                    {"coordinator_state",Str(exit,"coordinator_state")}}},
                {"coordinator_report",report==null?null:new Dictionary<string,object>{
                    {"state",Str(report,"state")},
                    {"finished_at",report.ContainsKey("finished_at")?report["finished_at"]:0},
                    {"written",Flag(report,"written")}}},
                {"revision_consistent",null},{"runtime_revision",null},
                {"report_runtime_revision",null},{"needs_attention",false},
                {"note","恢复只读取持久化状态；急停与暂停保持锁存，普通重开不会解除。"}}},
            {"runtime",null},
            {"protocol",new Dictionary<string,object>{
                {"contract","1.2"},
                {"exit_prepare","/api/admin/components/exit/prepare"},
                {"exit_execute","/api/admin/components/exit"},
                {"exit_receipt","data/desktop-shell-exit.json"},
                {"restart_flag","--recover"}}}
        };
        WriteJson(ShellStatePath(),state);
    }

    async Task MarkShellRunning(){
        var state=ReadJson(ShellStatePath());
        if(state==null)return;
        var runtime=await Task.Run(delegate{return RuntimeSnapshot();});
        state["phase"]="running";
        state["runtime"]=runtime;
        var recover=state.ContainsKey("recover")?state["recover"] as Dictionary<string,object>:null;
        if(recover!=null){
            var report=ReadJson(ExitReportPath());
            int reportRevision=-1;
            if(report!=null&&report.ContainsKey("after")&&report["after"] is Dictionary<string,object>){
                var after=(Dictionary<string,object>)report["after"];
                if(after.ContainsKey("runtime_revision"))int.TryParse(Str(after,"runtime_revision"),out reportRevision);
            }
            int runtimeRevision=-1;
            if(Flag(runtime,"available"))int.TryParse(Str(runtime,"revision"),out runtimeRevision);
            recover["report_runtime_revision"]=reportRevision;
            recover["runtime_revision"]=runtimeRevision;
            bool consistent=reportRevision>=0&&runtimeRevision>=0&&reportRevision<=runtimeRevision;
            recover["revision_consistent"]=(reportRevision<0||runtimeRevision<0)?null:(object)consistent;
            var exit=ReadJson(ShellExitPath());
            bool attention=!consistent&&reportRevision>=0&&runtimeRevision>=0;
            if(exit!=null&&!Flag(exit,"verified"))attention=true;
            if(Flag(runtime,"emergency"))attention=true;
            recover["needs_attention"]=attention;
            // Emergency, pause and dispatch state are only read. Advancing the
            // generation must not release a latch or revive old candidates.
            if(Flag(runtime,"emergency"))recover["emergency_preserved"]=true;
            if(Flag(runtime,"paused"))recover["pause_preserved"]=true;
        }
        WriteJson(ShellStatePath(),state);
        if(Program.Recover)BeginInvoke((MethodInvoker)delegate{MessageBox.Show(this,RecoverySummary(),"Fabula 恢复检查",MessageBoxButtons.OK,MessageBoxIcon.Information);});
    }

    string RecoverySummary(){
        var state=ReadJson(ShellStatePath());
        if(state==null)return "未找到启动状态文件。";
        var recover=state.ContainsKey("recover")?state["recover"] as Dictionary<string,object>:null;
        var runtime=state.ContainsKey("runtime")?state["runtime"] as Dictionary<string,object>:null;
        var builder=new StringBuilder();
        builder.AppendLine("启动代次："+Str(state,"generation")+"（上次 "+Str(state,"previous_generation")+"）");
        if(recover!=null){
            builder.AppendLine("恢复请求：已启用");
            builder.AppendLine("退出报告 revision："+Str(recover,"report_runtime_revision")+"；当前 revision："+Str(recover,"runtime_revision"));
            string consistent=Str(recover,"revision_consistent");
            builder.AppendLine("状态一致："+(consistent==""?"未知（缺少报告或运行时）":consistent));
            var lastExit=recover.ContainsKey("last_exit")?recover["last_exit"] as Dictionary<string,object>:null;
            builder.AppendLine("上次退出回执："+(lastExit==null?"无":(Flag(lastExit,"verified")?"已验证":"未验证（"+Str(lastExit,"coordinator_state")+"）")));
            builder.AppendLine("急停："+(Flag(runtime,"emergency")?"保持锁存，不会自动解除":"未锁存"));
            builder.AppendLine("暂停："+(Flag(runtime,"paused")?"保持有效，需显式恢复":"无全局暂停"));
            builder.AppendLine("需要关注："+(Flag(recover,"needs_attention")?"是，请检查 data/desktop-shell-exit.json":"否"));
        }
        builder.AppendLine();
        builder.Append("恢复不会解除急停、暂停或重放旧候选；本机派发与真实传输状态以统一状态接口为准。");
        return builder.ToString();
    }

    // Ordered exit: prepare -> confirm -> execute. A changed revision, grant or
    // ownership invalidates the token; only one fresh preview is requested.
    async Task<Dictionary<string,object>> OrderedExit(){
        string payload=json.Serialize(new Dictionary<string,object>{{"reason","原生壳退出"},{"operator","原生壳"}});
        var preview=await Task.Run(delegate{return Request("POST","/api/admin/components/exit/prepare",payload,4000);});
        var result=new Dictionary<string,object>{
            {"prepare",ReplyView(preview)},{"reprepared",false},{"execute",null}};
        if(preview.Ok&&preview.Body!=null&&!Flag(preview.Body,"ready")){
            ShowWindow();
            bool proceed=MessageBox.Show(this,"组件退出预览存在阻塞项：\n"+BlockerText(preview.Body)+"\n\n仍然退出？已进入传输的派发不会撤回。","Fabula",MessageBoxButtons.YesNo,MessageBoxIcon.Warning)==DialogResult.Yes;
            if(!proceed){result["cancelled"]=true;return result;}
            Hide();
        }
        string confirm=preview.Ok&&preview.Body!=null?Str(preview.Body,"token"):"";
        if(confirm==""){result["error"]="exit_prepare_failed";return result;}
        var executed=await Task.Run(delegate{return ExecuteExit(confirm,6);});
        if(!executed.Ok&&(executed.Code=="state_changed"||executed.Code=="confirm_expired")){
            var again=await Task.Run(delegate{return Request("POST","/api/admin/components/exit/prepare",payload,4000);});
            result["reprepared"]=true;result["prepare"]=ReplyView(again);
            string fresh=again.Ok&&again.Body!=null?Str(again.Body,"token"):"";
            if(fresh!="")executed=await Task.Run(delegate{return ExecuteExit(fresh,1);});
        }
        result["execute"]=ReplyView(executed);
        return result;
    }
    ShellReply ExecuteExit(string confirm,int waitSeconds){
        return Request("POST","/api/admin/components/exit",
            json.Serialize(new Dictionary<string,object>{
                {"token",confirm},{"operator","原生壳"},{"reason","原生壳退出"},
                {"wait_seconds",waitSeconds}}),15000);
    }
    string BlockerText(Dictionary<string,object> body){
        var blockers=body!=null&&body.ContainsKey("blockers")?body["blockers"] as object[]:null;
        if(blockers==null||blockers.Length==0)return "· 预览未就绪（未返回阻塞明细）";
        var lines=new List<string>();
        foreach(var item in blockers){
            var entry=item as Dictionary<string,object>;
            if(entry==null)continue;
            lines.Add("· "+Str(entry,"label")+"："+Str(entry,"reason"));
        }
        return string.Join("\n",lines.ToArray());
    }

    ShellReply Quit(int timeout=2500){
        var reply=new ShellReply();
        if(String.IsNullOrEmpty(service)||String.IsNullOrEmpty(token)){reply.Error="没有本机服务会话令牌。";return reply;}
        try{
            var req=(HttpWebRequest)WebRequest.Create(service+"/api/desktop/quit");
            req.Proxy=null;req.Method="POST";req.ContentLength=0;req.Timeout=timeout;req.ReadWriteTimeout=timeout;
            req.Headers["Authorization"]="Bearer "+token;
            using(var response=(HttpWebResponse)req.GetResponse()){reply.Ok=true;reply.Status=(int)response.StatusCode;}
        }catch(WebException exc){var response=exc.Response as HttpWebResponse;if(response!=null)reply.Status=(int)response.StatusCode;reply.Error=exc.Message;}
        catch(Exception exc){reply.Error=exc.Message;}
        return reply;
    }

    static Dictionary<string,object> ReplyView(ShellReply value){
        if(value==null)return null;
        var view=new Dictionary<string,object>{
            {"ok",value.Ok},{"status",value.Status},{"error",value.Error},{"code",value.Code}};
        if(value.Body!=null){
            if(value.Body.ContainsKey("state"))view["state"]=value.Body["state"];
            if(value.Body.ContainsKey("ready"))view["ready"]=value.Body["ready"];
            if(value.Body.ContainsKey("token"))view["token_issued"]=true;
            if(value.Body.ContainsKey("written"))view["written"]=value.Body["written"];
            if(value.Body.ContainsKey("blockers")){
                var blockers=value.Body["blockers"] as object[];
                view["blockers"]=blockers==null?0:blockers.Length;
            }
        }
        return view;
    }

    void WriteExitReceipt(string mode,bool backendOwned,bool backendExited,string coordinatorState,
                          Dictionary<string,object> ordered,ShellReply quit){
        var receipt=new Dictionary<string,object>{
            {"schema",1},{"written_by","Fabula.exe (native shell)"},
            {"written_at",DateTime.UtcNow.ToString("o")},
            {"shell_pid",Process.GetCurrentProcess().Id},
            {"generation",generation},{"started_at",startedAt},
            {"mode",mode},{"backend_owned",backendOwned},
            {"backend_exited",backendOwned?(object)backendExited:null},
            {"coordinator_state",coordinatorState},
            {"verified",backendOwned&&backendExited&&(coordinatorState=="completed"||coordinatorState=="partial")},
            {"prepare",ordered==null?null:ordered["prepare"]},
            {"reprepared",ordered!=null&&Flag(ordered,"reprepared")},
            {"execute",ordered==null?null:ordered["execute"]},
            {"quit",ReplyView(quit)},
            {"paths",new Dictionary<string,object>{
                {"state","data/desktop-shell-state.json"},
                {"coordinator_report","data/component-exit-report.json"}}},
            {"note","回执由原生壳写入；壳自身进程退出请结合进程状态核验。消息发送结果以统一网关回执为准。"}
        };
        WriteJson(ShellExitPath(),receipt);
    }

    async Task Start() {
        try {
            Directory.CreateDirectory(Path.Combine(Program.Root,".tmp"));
            Directory.CreateDirectory(Path.Combine(Program.Root,"data"));
            BeginShellState();
            // Fail early on a read-only archive/Program Files location.
            string probe=Path.Combine(Program.Root,".tmp","write-probe");File.WriteAllText(probe,"",Encoding.UTF8);File.Delete(probe);
            if(Program.Connect!="")service=Program.Connect;
            else {
                hint.Text="正在启动…";CenterSplash();
                token=Guid.NewGuid().ToString("N")+Guid.NewGuid().ToString("N");
                ready=Path.Combine(Program.Root,".tmp","desktop-ready-"+Guid.NewGuid().ToString("N")+".json");
                var start=new ProcessStartInfo(Path.Combine(Program.Root,"runtime","python.exe"),"-X utf8 -B desktop/serve.py "+Path.GetFileName(ready));
                start.WorkingDirectory=Program.Root;start.UseShellExecute=false;start.CreateNoWindow=true;start.RedirectStandardOutput=true;start.RedirectStandardError=true;
                start.StandardOutputEncoding=Encoding.UTF8;start.StandardErrorEncoding=Encoding.UTF8;
                foreach(string key in new[]{"PYTHONHOME","PYTHONPATH","API_KEY","API_BASE","MODEL","REPLY_ONEBOT_URL","REPLY_ONEBOT_TOKEN","REPLY_ONEBOT_WS_URL","REPLY_ONEBOT_WS_TOKEN","REPLY_ONEBOT_WS_TOKEN_MODE","DSH_HOME","DEEPSEEK_HARNESS_RUNTIME_MODE"})start.EnvironmentVariables.Remove(key);
                start.EnvironmentVariables["CHATWEAVE_SESSION_TOKEN"]=token;
                start.EnvironmentVariables["PYTHONUTF8"]="1";
                start.EnvironmentVariables["PYTHONDONTWRITEBYTECODE"]="1";
                RotateServiceLog();
                owner=new Job();backend=new Process();backend.StartInfo=start;
                backend.OutputDataReceived+=delegate{};
                backend.ErrorDataReceived+=delegate(object sender,DataReceivedEventArgs e){if(e.Data!=null)lock(logLock){try {var log=Path.Combine(Program.Root,".tmp","desktop-service.log");if(!File.Exists(log)||new FileInfo(log).Length<1048576)File.AppendAllText(log,e.Data+Environment.NewLine,Encoding.UTF8);}catch{}}};
                backend.Start();owner.Add(backend);backend.BeginOutputReadLine();backend.BeginErrorReadLine();
                for(int i=0;i<600&&!File.Exists(ready);i++){if(closing)return;if(backend.HasExited)throw new Exception("本机服务启动失败。诊断保存在 .tmp/desktop-service.log。");await Task.Delay(150);}
                if(!File.Exists(ready))throw new Exception("本机服务启动超时，请检查是否完整解压。");
                // The backend writes the ready file right after binding its port;
                // antivirus or a file watcher may briefly hold it open. Retry the
                // read instead of failing the whole launch on a sharing violation.
                string readyText=null;
                for(int i=0;i<20;i++){try{readyText=File.ReadAllText(ready,Encoding.UTF8);break;}catch(IOException){Thread.Sleep(100);}}
                if(readyText==null)throw new Exception("本机服务已就绪，但就绪文件被其他程序占用。请稍后重试。");
                var data=json.Deserialize<System.Collections.Generic.Dictionary<string,object>>(readyText);service=(string)data["url"];
            }
            var status=await Task.Run(()=>GetJson("/api/desktop/status"));
            var statusData=(System.Collections.Generic.Dictionary<string,object>)status;
            string appName=statusData!=null&&statusData.ContainsKey("app")?Convert.ToString(statusData["app"]):"";
            if(appName!="ChatWeave" && appName!="Tulpa" && appName!="Fabula")throw new Exception("目标服务不是兼容的 Fabula 工作台。");
            hint.Text="正在载入界面…";CenterSplash();
            string webviewDataDir=Path.Combine(Program.Root,"data","desktop-webview");
            string bundledBrowser=Path.Combine(Program.Root,"_internal","WebView2");
            string browser=File.Exists(Path.Combine(bundledBrowser,"msedgewebview2.exe"))?bundledBrowser:null;
            Exception webviewError=null;
            if(browser==null){
                try{
                    string version=CoreWebView2Environment.GetAvailableBrowserVersionString();
                    if(String.IsNullOrEmpty(version))throw new WebView2RuntimeNotFoundException("未检测到系统 WebView2 Runtime。");
                }catch(Exception ex){
                    webviewError=ex;
                }
            }
            if(webviewError==null){
                var options=new CoreWebView2EnvironmentOptions();
#if QA
                // Test build only: exercise the actual WebView2 DOM/rendering with
                // Playwright. The distributed executable has no debugging endpoint.
                int qaPort;
                if(Int32.TryParse(Environment.GetEnvironmentVariable("CHATWEAVE_QA_PORT"),out qaPort)&&qaPort>=1024&&qaPort<=65535)
                    options.AdditionalBrowserArguments="--remote-debugging-port="+qaPort;
#endif
                try{
                    var env=await CoreWebView2Environment.CreateAsync(browser,webviewDataDir,options);
                    if(closing)return;
                    view.Dock=DockStyle.Fill;view.DefaultBackgroundColor=BackColor;Controls.Add(view);view.BringToFront();
                    await view.EnsureCoreWebView2Async(env);
                }catch(Exception ex){
                    webviewError=ex;
                }
            }
            if(webviewError!=null){
                if(closing)return;
                if(HandleWebView2Failure(webviewError,webviewDataDir)){
                    loaded=true;health.Start();
                    await MarkShellRunning();
                    HideToTray();
                    return;
                }
                closing=true;Close();return;
            }
            view.CoreWebView2.Settings.AreDevToolsEnabled=false;
            view.CoreWebView2.Settings.AreBrowserAcceleratorKeysEnabled=false;
            view.CoreWebView2.Settings.IsStatusBarEnabled=false;
            view.CoreWebView2.Settings.AreDefaultContextMenusEnabled=false;
            view.CoreWebView2.Settings.IsPasswordAutosaveEnabled=false;
            view.CoreWebView2.Settings.IsGeneralAutofillEnabled=false;
            view.CoreWebView2.DownloadStarting+=(s,e)=>{
                string uri=e.DownloadOperation.Uri;
                if(!(uri.StartsWith("blob:"+service+"/")||uri==service+"/api/desktop/runtime-logs/export"))return;
                var extension=Path.GetExtension(e.ResultFilePath??"").ToLowerInvariant();
                if(extension!=".txt"&&extension!=".jsonl")extension=".json";
                using(var picker=new SaveFileDialog{Title="保存本地导出（正文仅在明确勾选时包含）",Filter="JSON 记录 (*.json)|*.json|可读文本 (*.txt)|*.txt|JSONL 记录 (*.jsonl)|*.jsonl",FilterIndex=extension==".txt"?2:extension==".jsonl"?3:1,FileName="Fabula-export"+extension,DefaultExt=extension.TrimStart('.'),AddExtension=true}){
                    if(picker.ShowDialog(this)!=DialogResult.OK){e.Cancel=true;return;}
                    e.ResultFilePath=picker.FileName;
                }
                var operation=e.DownloadOperation;
                operation.StateChanged+=(sender,args)=>{
                    if(operation.State==CoreWebView2DownloadState.Interrupted)
                        MessageBox.Show(this,"运行日志未保存完成："+operation.InterruptReason,"Fabula",MessageBoxButtons.OK,MessageBoxIcon.Warning);
                };
            };
            view.CoreWebView2.NavigationStarting+=(s,e)=>{
                if(e.Uri.StartsWith("blob:"+service+"/"))return;
                Uri uri;if(!Uri.TryCreate(e.Uri,UriKind.Absolute,out uri)) {e.Cancel=true;return;}
                if(uri.GetLeftPart(UriPartial.Authority)!=service){e.Cancel=true;}
            };
            view.CoreWebView2.NewWindowRequested+=(s,e)=>{e.Handled=true;Uri uri;if(Uri.TryCreate(e.Uri,UriKind.Absolute,out uri)&&(uri.Scheme=="https"||uri.Scheme=="http"))Process.Start(new ProcessStartInfo(uri.AbsoluteUri){UseShellExecute=true});};
            view.CoreWebView2.PermissionRequested+=(s,e)=>{e.State=CoreWebView2PermissionState.Deny;};
            await view.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync("window.TULPA_FOLDER_PICKER=true;");
            view.CoreWebView2.WebMessageReceived+=(s,e)=>{
                Uri source;if(!Uri.TryCreate(e.Source,UriKind.Absolute,out source)||source.GetLeftPart(UriPartial.Authority)!=service)return;
                string command;try{command=e.TryGetWebMessageAsString();}catch{return;}
                if(command=="fabula-theme:claude"){ApplyThemeIcon("claude");return;}
                if(command=="tulpa-open-qq"){
                    if(Environment.GetEnvironmentVariable("TULPA_DELIVERY_CHECK")=="1"){
                        MessageBox.Show(this,"当前为隔离启动验收，未启动真实 QQ。正常双击 Fabula.exe 后可使用此入口。","Fabula");return;
                    }
                    try{
                        var processes=Process.GetProcessesByName("QQ");
                        bool running=processes.Length>0;foreach(var process in processes)process.Dispose();
                        if(running){MessageBox.Show(this,"QQ 已在运行。请在 QQ 窗口完成必要的本人登录；Fabula 会自动检测。","Fabula");return;}
                        string preference=Path.Combine(Program.Root,"data","qq-launch.json"),executable="";
                        if(File.Exists(preference)){
                            var saved=json.DeserializeObject(File.ReadAllText(preference,Encoding.UTF8)) as Dictionary<string,object>;
                            executable=Str(saved,"path");
                        }
                        if(!File.Exists(executable)||!String.Equals(Path.GetFileName(executable),"QQ.exe",StringComparison.OrdinalIgnoreCase)){
                            using(var picker=new OpenFileDialog{Title="首次选择已安装 QQ 的 QQ.exe（不保存登录凭据）",Filter="QQ 程序 (QQ.exe)|QQ.exe",CheckFileExists=true}){
                                if(picker.ShowDialog(this)!=DialogResult.OK)return;
                                executable=Path.GetFullPath(picker.FileName);
                            }
                            if(!String.Equals(Path.GetFileName(executable),"QQ.exe",StringComparison.OrdinalIgnoreCase))throw new Exception("请选择已安装 QQ 的 QQ.exe。");
                            WriteJson(preference,new {path=executable});
                        }
                        Process.Start(new ProcessStartInfo(executable){UseShellExecute=true,WorkingDirectory=Path.GetDirectoryName(executable)});
                    }catch(Exception error){MessageBox.Show(this,"QQ 未能启动："+error.Message,"Fabula");}
                    return;
                }
                const string prefix="tulpa-pick-snowluma-folder:";
                if(command==null||!command.StartsWith(prefix)||command.Length>150)return;
                string requestId=command.Substring(prefix.Length),selected="";
                using(var picker=new FolderBrowserDialog{Description="选择已解压的 SnowLuma 文件夹",ShowNewFolderButton=false}){
                    if(picker.ShowDialog(this)==DialogResult.OK)selected=picker.SelectedPath;
                }
                view.CoreWebView2.PostWebMessageAsJson(json.Serialize(new {kind="snowluma-folder",requestId=requestId,path=selected}));
            };
#if QA
            view.CoreWebView2.WebMessageReceived+=(s,e)=>{if(e.Source.StartsWith(service+"/")){var command=e.TryGetWebMessageAsString();if(command=="chatweave-qa-close"){exitRequested=true;Close();}else if(command=="tulpa-qa-hide")Close();else if(command=="tulpa-qa-show")ShowWindow();}};
#endif
            view.CoreWebView2.Navigate(service+"/?desktop=1");
            loaded=true;health.Start();
            await MarkShellRunning();
            if(Program.Background)HideToTray();
        } catch(Exception e){if(!closing){MessageBox.Show(this,e.Message,"Fabula 启动提示",MessageBoxButtons.OK,MessageBoxIcon.Information);closing=true;Close();}}
    }
    async void OnClosing(object sender,FormClosingEventArgs e) {
        if(closing){Cleanup();return;}
        bool needFinalClose=false;
        try {
            if(e.CloseReason==CloseReason.WindowsShutDown||e.CloseReason==CloseReason.TaskManagerClosing){
                closing=true;health.Stop();
                bool owned=Program.Connect=="";
                ShellReply shutdownQuit=null;
                bool shutdownExited=IsBackendExited();
                if(owned&&!shutdownExited&&!String.IsNullOrEmpty(service)&&!String.IsNullOrEmpty(token)){
                    shutdownQuit=Quit(1500);
                    try{if(backend!=null&&!backend.HasExited)backend.WaitForExit(1500);}catch{}
                    shutdownExited=IsBackendExited();
                }
                WriteExitReceipt("system_shutdown",owned,shutdownExited,"not_run",null,shutdownQuit);
                return;
            }
            e.Cancel=true;
            if(closePending)return;closePending=true;
            if(loaded&&!IsBackendExited()){
                try {
                    if(!exitRequested){
                        var prefs=(System.Collections.Generic.Dictionary<string,object>)await Task.Run(()=>GetJson("/api/desktop/preferences"));
                        if(prefs!=null&&Flag(prefs,"background")){closePending=false;HideToTray();return;}
                    }
                    var status=(System.Collections.Generic.Dictionary<string,object>)await Task.Run(()=>GetJson("/api/desktop/status"));
                    if(status!=null&&Flag(status,"busy")&&MessageBox.Show(this,"还有任务正在执行。退出会停止当前任务，已保存的内容会保留。\n\n现在退出？","Fabula",MessageBoxButtons.YesNo,MessageBoxIcon.Question)!=DialogResult.Yes){closePending=false;exitRequested=false;return;}
                }catch{}
            }
            closing=true;needFinalClose=true;health.Stop();
            Text="Fabula · 正在安全收尾…";
            tray.Text="Fabula · 正在安全收尾…";
            hint.Text="正在安全收尾…";CenterSplash();
            Hide();
            bool backendOwned=Program.Connect=="";
            bool backendExited=IsBackendExited();
            string coordinatorState="not_run";
            Dictionary<string,object> ordered=null;
            ShellReply quit=null;
            if(backendOwned&&loaded&&!backendExited&&service!="") {
                // The exit protocol stops new work, retires engines, pauses globally
                // and stops only verified-owned components. It cannot recall sent
                // messages or stop external controllers.
                ordered=await OrderedExit();
                if(Flag(ordered,"cancelled")){
                    // The user declined after reviewing blockers; keep running.
                    closePending=false;exitRequested=false;closing=false;needFinalClose=false;
                    Text="Fabula";tray.Text="Fabula · 本机资料服务";
                    ShowWindow();health.Start();return;
                }
                var execute=ordered["execute"] as Dictionary<string,object>;
                coordinatorState=execute!=null&&Flag(execute,"ok")?Str(execute,"state"):"unknown";
                // Legacy quit remains the transport stop for the desktop service we
                // own; it is not used as proof that the shell or components exited.
                quit=await Task.Run(delegate{return Quit(2500);});
                var proc=backend;
                bool exited=proc==null||await Task.Run(delegate{try{return proc.WaitForExit(6000);}catch{return true;}});
                backendExited=exited||IsBackendExited();
            }
            WriteExitReceipt(Program.Connect==""?"owned":"connect",backendOwned,backendExited,coordinatorState,ordered,quit);
        } catch {} finally {
            if(closing){
                Cleanup();
                if(needFinalClose&&!IsDisposed){try{Close();}catch{}}
            }
        }
    }
    void Cleanup(){
        if(cleaned)return;cleaned=true;
        try{health.Stop();}catch{}
        try{tray.Visible=false;tray.Dispose();}catch{}
        try{view.Dispose();}catch{}
        try{if(logo.Image!=null){logo.Image.Dispose();logo.Image=null;}}catch{}
        try{if(owner!=null){owner.Dispose();owner=null;}}catch{}
        try{if(backend!=null){backend.Dispose();backend=null;}}catch{}
        if(ready!="")try{File.Delete(ready);}catch{}
    }
}

sealed class Job:IDisposable {
    IntPtr handle;
    [StructLayout(LayoutKind.Sequential)]struct Basic {public long UserTime,JobTime;public uint Flags;public UIntPtr Min,Max;public uint Active;public UIntPtr Affinity;public uint Priority,Scheduling;}
    [StructLayout(LayoutKind.Sequential)]struct IO {public ulong ReadOps,WriteOps,OtherOps,ReadBytes,WriteBytes,OtherBytes;}
    [StructLayout(LayoutKind.Sequential)]struct Extended {public Basic Basic;public IO IO;public UIntPtr ProcessMemory,JobMemory,PeakProcess,PeakJob;}
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode)]static extern IntPtr CreateJobObject(IntPtr attr,string name);
    [DllImport("kernel32.dll",SetLastError=true)]static extern bool SetInformationJobObject(IntPtr job,int type,ref Extended info,uint length);
    [DllImport("kernel32.dll",SetLastError=true)]static extern bool AssignProcessToJobObject(IntPtr job,IntPtr process);
    [DllImport("kernel32.dll")]static extern bool CloseHandle(IntPtr handle);
    public Job(){handle=CreateJobObject(IntPtr.Zero,null);var info=new Extended();info.Basic.Flags=0x2000;if(handle==IntPtr.Zero||!SetInformationJobObject(handle,9,ref info,(uint)Marshal.SizeOf(info)))throw new Exception("无法建立本机服务进程管理。");}
    public void Add(Process p){if(!AssignProcessToJobObject(handle,p.Handle)){try{p.Kill();}catch{}throw new Exception("无法托管本机服务进程。");}}
    public void Dispose(){if(handle!=IntPtr.Zero){CloseHandle(handle);handle=IntPtr.Zero;}}
}
