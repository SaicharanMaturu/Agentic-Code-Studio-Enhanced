"use client";

import { useState } from "react";
import { Header } from "@/components/Header";
import { Sidebar, SupportedLanguage } from "@/components/Sidebar";
import { Timeline } from "@/components/Timeline";
import { CodeBlock } from "@/components/CodeBlock";
import { AlertTriangle, CheckCircle2, Code2 } from "lucide-react";

export type AgentEvent = {
  agent: string;
  message: string;
  timestamp?: string;
  metadata?: any;
};

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

const DEFAULT_SAMPLES: Record<"fix" | "optimize" | "security", { code: string; language: SupportedLanguage }> = {
  fix: {
    code: "def add(a, b):\n    return a - b  # Bug: subtraction instead of addition",
    language: "python",
  },
  optimize: {
    code: "def two_sum(nums, target):\n    for i in range(len(nums)):\n        for j in range(i + 1, len(nums)):\n            if nums[i] + nums[j] == target:\n                return [i, j]\n    return []",
    language: "python",
  },
  security: {
    code: "SELECT * FROM users WHERE username = '\" + user_input + \"' AND password = '\" + password_input + \"';",
    language: "sql",
  },
};

export default function Home() {
  const [mode, setMode] = useState<"fix" | "optimize" | "security">("fix");
  const [inputCode, setInputCode] = useState(DEFAULT_SAMPLES.fix.code);
  const [bugDescription, setBugDescription] = useState("The add function returns the wrong result. It seems to subtract instead of add.");
  const [testInput, setTestInput] = useState("");
  const [language, setLanguage] = useState<SupportedLanguage>("python");
  const [complexityData, setComplexityData] = useState<{
    origTime?: string;
    origSpace?: string;
    optTime?: string;
    optSpace?: string;
  }>({});
  const [processing, setProcessing] = useState(false);
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [workflowStatus, setWorkflowStatus] = useState<string | null>(null);

  const handleModeChange = (nextMode: "fix" | "optimize" | "security") => {
    if (nextMode !== mode) {
      setEvents([]);
      setComplexityData({});
      setWorkflowStatus(null);
    }
    setMode(nextMode);

    const isUntouchedSample = Object.values(DEFAULT_SAMPLES).some(
      (sample) => sample.code.trim() === inputCode.trim()
    );
    if (isUntouchedSample) {
      setInputCode(DEFAULT_SAMPLES[nextMode].code);
      setLanguage(DEFAULT_SAMPLES[nextMode].language);
      return;
    }

    if (nextMode !== "security" && !["python", "cpp", "java"].includes(language)) {
      setLanguage("python");
    }
  };

  const parseLogEvent = (logStr: string): AgentEvent => {
    const timestamp = new Date().toLocaleTimeString();
    let agent = "System";
    let message = logStr;
    const metadata: Record<string, any> = {};

    if (logStr.startsWith("Developer Error:")) {
      agent = "Error";
      message = logStr.replace("Developer Error:", "").trim();
    } else if (logStr.startsWith("Error Details:")) {
      agent = "Error";
      message = logStr.replace("Error Details:", "").trim();
    } else if (logStr.startsWith("System Warning:")) {
      agent = "Error";
      message = logStr.replace("System Warning:", "").trim();
    } else if (logStr.startsWith("Developer:")) {
      agent = mode === "optimize" ? "Optimizer" : mode === "security" ? "Security Engineer" : "Developer";
      message = logStr.replace("Developer:", "").trim();
    } else if (logStr.startsWith("Critic:")) {
      agent = "Critic";
      message = logStr.replace("Critic:", "").trim();
      if (message.toUpperCase().startsWith("APPROVED")) metadata.status = "approved";
      if (message.toUpperCase().startsWith("REJECTED")) metadata.status = "rejected";
    } else if (logStr.startsWith("Tester:")) {
      agent = "Tester";
      message = logStr.replace("Tester:", "").trim();
      if (message.toUpperCase().startsWith("PASSED")) metadata.status = "passed";
      if (message.toUpperCase().startsWith("FAILED")) metadata.status = "failed";
    } else if (logStr.startsWith("System:")) {
      agent = "System";
      message = logStr.replace("System:", "").trim();
    }

    return {
      agent,
      message,
      timestamp,
      metadata: Object.keys(metadata).length > 0 ? metadata : undefined,
    };
  };

  const startProcess = async () => {
    setProcessing(true);
    setEvents([]);
    setComplexityData({});
    setWorkflowStatus(null);

    let endpoint = `${API_BASE_URL}/api/bug-fix`;
    if (mode === "optimize") endpoint = `${API_BASE_URL}/api/optimize`;
    if (mode === "security") endpoint = `${API_BASE_URL}/api/security`;

    let payload: Record<string, string> = {};
    if (mode === "fix") {
      payload = { issue: bugDescription, code: inputCode, language };
    } else if (mode === "optimize") {
      payload = { code: inputCode, test_code: testInput, language };
    } else {
      payload = { code: inputCode, language };
    }

    try {
      const response = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const detail = typeof data?.detail === "string" ? data.detail : `Server returned ${response.status}`;
        throw new Error(detail);
      }

      const nextEvents: AgentEvent[] = [];
      if (Array.isArray(data.logs)) {
        for (const logStr of data.logs) {
          nextEvents.push(parseLogEvent(String(logStr)));
        }
      }

      if (data.complexity) {
        setComplexityData({
          origTime: data.complexity.orig_time,
          origSpace: data.complexity.orig_space,
          optTime: data.complexity.opt_time,
          optSpace: data.complexity.opt_space,
        });
      }

      setWorkflowStatus(typeof data.status === "string" ? data.status : null);

      if (data.final_code) {
        const agentLabel =
          mode === "optimize"
            ? "Optimizer"
            : mode === "security"
            ? "Security Engineer"
            : "Developer";
        nextEvents.push({
          agent: agentLabel,
          message: `Workflow completed (status: ${data.status || "done"}).`,
          timestamp: new Date().toLocaleTimeString(),
          metadata: { code: data.final_code, status: data.status },
        });
      }

      setEvents(nextEvents);
    } catch (error: any) {
      setWorkflowStatus("error");
      setEvents([
        {
          agent: "System Error",
          message: error?.message || "Request failed",
          timestamp: new Date().toLocaleTimeString(),
        },
      ]);
    } finally {
      setProcessing(false);
    }
  };

  const latestCodeEvent = events.slice().reverse().find((e) => e.metadata?.code);
  const latestCode = latestCodeEvent?.metadata?.code;
  const latestCodeAgent = latestCodeEvent?.agent;
  const outputTitle =
    mode === "optimize"
      ? "Optimized Code"
      : mode === "security"
      ? "Secured Code"
      : "Proposed Fix";

  return (
    <main className="flex flex-col h-full relative overflow-hidden">
      {/* Background Effects */}
      <div className="absolute inset-0 -z-10 bg-[#05050a]">
        <div className="absolute inset-0 bg-[linear-gradient(rgba(18,18,27,0.8)_1px,transparent_1px),linear-gradient(90deg,rgba(18,18,27,0.8)_1px,transparent_1px)] bg-[size:40px_40px] [mask-image:radial-gradient(ellipse_80%_50%_at_50%_50%,#000_70%,transparent_100%)]" />
        <div className="absolute inset-0 bg-[radial-gradient(circle_800px_at_50%_200px,rgba(29,78,216,0.15),transparent)]" />
        <div className="scanlines" />
      </div>

      <Header mode={mode} setMode={handleModeChange} apiBaseUrl={API_BASE_URL} />

      <div className="flex-1 flex overflow-hidden p-6 gap-6">
        <div className="w-[30%] h-full flex flex-col">
          <Sidebar
            mode={mode}
            inputCode={inputCode}
            setInputCode={setInputCode}
            bugDescription={bugDescription}
            setBugDescription={setBugDescription}
            testInput={testInput}
            setTestInput={setTestInput}
            startProcess={startProcess}
            processing={processing}
            language={language}
            setLanguage={setLanguage}
            complexityData={complexityData}
          />
        </div>

        <div className="w-[30%] h-full hud-panel rounded-xl relative flex flex-col overflow-hidden">
          <div className="absolute top-0 left-0 px-4 py-1 bg-blue-500/10 border-b border-r border-blue-500/30 text-[10px] font-mono text-blue-400 uppercase tracking-widest">
            Live Feed // Secure Channel
          </div>
          <div className="flex-1 overflow-hidden mt-7 flex flex-col">
            <Timeline events={events} processing={processing} originalCode={inputCode} language={language} />
          </div>
        </div>

        <div className="flex-1 h-full hud-panel rounded-xl relative flex flex-col overflow-hidden">
          <div
            className={`absolute top-0 right-0 px-4 py-1 border-b border-l text-[10px] font-mono uppercase tracking-widest ${
              workflowStatus === "failed" || workflowStatus === "error"
                ? "bg-red-500/10 border-red-500/30 text-red-400"
                : "bg-green-500/10 border-green-500/30 text-green-400"
            }`}
          >
            Output Module // {workflowStatus === "failed" || workflowStatus === "error" ? "Verification Failed" : "Generated Code"}
          </div>
          {latestCode ? (
            <div className="flex-1 overflow-auto p-4 pt-10">
              {(workflowStatus === "failed" || workflowStatus === "error") && (
                <div className="mb-3 px-3 py-2 rounded border border-red-500/30 bg-red-950/30 text-red-300 text-xs font-mono flex items-center gap-2">
                  <AlertTriangle className="w-4 h-4 text-red-400 shrink-0" />
                  <span>Verification failed (status: {workflowStatus}). This candidate output did not pass validation.</span>
                </div>
              )}
              <div className="flex items-center gap-2 mb-2 text-xs font-mono text-slate-400">
                {workflowStatus === "passed" ? (
                  <CheckCircle2 className="w-4 h-4 text-green-500" />
                ) : workflowStatus === "failed" || workflowStatus === "error" ? (
                  <AlertTriangle className="w-4 h-4 text-red-400" />
                ) : (
                  <Code2 className="w-4 h-4 text-blue-400" />
                )}
                <span>Generated by {latestCodeAgent}</span>
              </div>
              <CodeBlock
                code={latestCode}
                originalCode={inputCode}
                fileName={outputTitle}
                language={language}
              />
            </div>
          ) : (
            <div className="flex-1 flex flex-col items-center justify-center text-slate-600 font-mono text-xs uppercase tracking-widest gap-2">
              <div className="w-12 h-12 rounded-full border border-slate-800 flex items-center justify-center">
                <Code2 className="w-6 h-6 opacity-20" />
              </div>
              Waiting for code generation...
            </div>
          )}
        </div>
      </div>
    </main>
  );
}
