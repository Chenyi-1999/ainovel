import { useCallback, useEffect, useRef, useState } from "react";
import { KeyRound, Radio, RefreshCw, Save } from "lucide-react";
import { Feedback, type Api } from "./shared";

type Provider = {
  enabled: boolean;
  secure: boolean;
  configured: boolean;
  source: "file" | "environment" | "none";
  base_url: string;
  allowed_urls: string[];
  model: string;
};
type TestResult = { ok: boolean; model: string; message: string };

const sourceLabel: Record<Provider["source"], string> = {
  file: "由工作台配置",
  environment: "由服务器环境配置",
  none: "待配置",
};

type Props = {
  api: Api;
  locked: boolean;
  onConfigured: () => Promise<void>;
};

export default function ModelProvider({ api, locked, onConfigured }: Props) {
  const [provider, setProvider] = useState<Provider>();
  const [baseUrl, setBaseUrl] = useState("");
  const [model, setModel] = useState("");
  const [secret, setSecret] = useState("");
  const [reload, setReload] = useState(0);
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [test, setTest] = useState<TestResult>();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState<"save" | "test" | "models" | "">("");
  const [available, setAvailable] = useState<string[]>([]);
  const operation = useRef(false);

  const applyProvider = useCallback((next: Provider) => {
    setProvider(next);
    const allowCurrent = next.allowed_urls.includes(next.base_url);
    setModel(allowCurrent ? next.model : "");
    setBaseUrl(allowCurrent ? next.base_url : (next.allowed_urls[0] || ""));
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void api<Provider>("/provider", { signal: controller.signal }).then(result => {
      if (controller.signal.aborted) return;
      applyProvider(result);
      setLoadError("");
    }).catch(() => {
      if (!controller.signal.aborted) setLoadError("无法读取接口状态，请重新获取。");
    });
    return () => controller.abort();
  }, [api, applyProvider, reload]);

  const editable = !!provider?.enabled && !!provider.secure && provider.allowed_urls.length > 0;
  const changing = !!provider?.configured && (baseUrl !== provider.base_url || model.trim() !== provider.model);
  const checkedModel = model.trim();

  const readModels = async () => {
    if (!editable || operation.current || locked || !secret.trim() || !provider?.allowed_urls.includes(baseUrl)) return;
    operation.current = true;
    setBusy("models");
    setNotice("");
    setError("");
    setTest(undefined);
    setAvailable([]);
    try {
      const result = await api<{ models: string[] }>("/provider/models", {
        method: "POST", body: JSON.stringify({ base_url: baseUrl, api_key: secret.trim() }),
      });
      setAvailable(result.models);
      if (result.models.length) {
        setNotice("已读取 " + result.models.length + " 个候选模型。请选择支持文本生成的模型，保存后可测试权限。");
      } else {
        setNotice("接口未返回可用目录，请手动输入模型名称。");
      }
    } catch {
      setError("读取目录失败。请核对接口和新密钥，或手动输入已开通的模型名称。");
    } finally {
      operation.current = false;
      setBusy("");
    }
  };

  const save = async (event: React.FormEvent) => {
    event.preventDefault();
    if (operation.current || !editable || locked || !provider?.allowed_urls.includes(baseUrl) || !checkedModel || !secret.trim()) return;
    if (changing && !window.confirm("更换模型配置会更新创作各环节的默认模型，并重置温度和估算单价。确认更换？")) return;
    setBusy("save");
    operation.current = true;
    setError("");
    setNotice("");
    setTest(undefined);
    const body = JSON.stringify({ base_url: baseUrl, model: checkedModel, api_key: secret.trim() });
    setSecret("");
    setAvailable([]);
    try {
      const next = await api<Provider>("/provider", { method: "PUT", body });
      applyProvider(next);
      setNotice("接口与密钥已保存。");
      try {
        await onConfigured();
      } catch {
        setError("接口已保存，模型设置暂时未刷新。可退出本页后重开。");
      }
    } catch (e) {
      // Validation responses supplied by old deployments may echo input values.
      // Keep the credential out of errors and other rendered text regardless.
      const message = e instanceof Error ? e.message : "";
      if (/^409\b/.test(message)) setError("有创作任务正在运行，请暂停后保存接口。");
      else if (/^403\b/.test(message)) setError("请通过部署提供的 HTTPS 或受信本机地址重新打开。");
      else setError("接口配置未保存。请确认服务地址、模型名称和新密钥后重试。");
    } finally {
      operation.current = false;
      setBusy("");
    }
  };

  const testConnection = async () => {
    if (operation.current || !provider?.secure || !provider.configured || locked) return;
    setBusy("test");
    operation.current = true;
    setError("");
    setNotice("");
    setTest(undefined);
    try {
      const response = await api<TestResult>("/provider/test", { method: "POST" });
      setTest(response);
    } catch {
      setError("接口测试暂时无法完成。请检查连接和模型设置。");
    } finally {
      operation.current = false;
      setBusy("");
    }
  };

  return <section className="provider-panel studio" aria-labelledby="provider-heading">
    <div className="provider-title">
      <KeyRound size={19} aria-hidden="true" />
      <div><h3 id="provider-heading">模型接口</h3>
        {provider && <p>{provider.configured ? sourceLabel[provider.source] : "尚未配置密钥"}
          {provider.configured && provider.base_url && <span> · {provider.base_url}</span>}</p>}
      </div>
    </div>
    {loadError && <div className="serial-reload">
      <Feedback error={loadError} />
      <button type="button" className="button outline small" onClick={() => setReload(value => value + 1)}>
        <RefreshCw size={14} /> 重新读取
      </button>
    </div>}
    {!provider && !loadError && <p className="studio-status" role="status">正在读取模型接口设置…</p>}
    {provider && !editable && <p className="studio-callout">{!provider.enabled
      ? "当前实例通过服务器配置管理密钥。请按部署说明配置。"
      : !provider.secure
        ? "填写密钥需使用部署提供的 HTTPS 或受信本机地址。"
        : "当前实例未开放可选的模型接口，请查看部署说明。"}</p>}
    {editable && <form className="studio-fields" onSubmit={save} autoComplete="off">
      <div className="serial-field-grid">
        <label>接口地址<select value={baseUrl} onChange={e => {
          setBaseUrl(e.target.value);
          setSecret("");
          setAvailable([]);
          setNotice("");
          setError("");
          setModel(e.target.value === provider.base_url ? provider.model : "");
          setTest(undefined);
        }} required disabled={!!busy || locked}>
          {provider.allowed_urls.map(url => <option key={url} value={url}>{url}</option>)}
        </select></label>
        <label>默认模型<input value={model} onChange={e => setModel(e.target.value)}
          placeholder="填写模型名，或在下方读取目录" maxLength={160} required disabled={!!busy || locked} /></label>
      </div>
      <label>{provider.configured ? "新的 API 密钥" : "API 密钥"}
        <input type="password" autoComplete="new-password" spellCheck={false} maxLength={1024}
          value={secret} onChange={e => { setSecret(e.target.value); setAvailable([]); setNotice(""); }}
          placeholder={provider.configured ? "替换或切换接口时填写" : "仅保存到服务端"} required disabled={!!busy || locked} />
      </label>
      <div className="studio-actions">
        <button type="button" className="button soft small" onClick={() => void readModels()}
          disabled={!!busy || locked || !secret.trim()}>
          <RefreshCw size={15} /> {busy === "models" ? "正在读取…" : "读取可选模型"}
        </button>
        <span className="serial-subtle">仅用本次填写的密钥向所选接口查询目录，查询不会保存设置或发送正文。</span>
      </div>
      {!!available.length && <label>候选模型
        <select value={available.includes(model) ? model : ""} disabled={!!busy || locked}
          onChange={e => { setModel(e.target.value); setTest(undefined); }}>
          <option value="">选择一个文本模型，或在上方手动输入</option>
          {available.map(id => <option key={id} value={id}>{id}</option>)}
        </select>
      </label>}
      <div className="studio-actions">
        <button className="button primary" type="submit" disabled={!!busy || locked || !secret.trim() || !checkedModel}>
          <Save size={15} /> {busy === "save" ? "正在保存…" : "保存接口与密钥"}
        </button>
        {locked && <span className="serial-subtle">创作任务运行时暂不可更换接口。</span>}
      </div>
    </form>}
    {provider?.secure && provider.configured && <div className="provider-test">
      <button className="button outline small" type="button" onClick={() => void testConnection()} disabled={!!busy || locked}>
        <Radio size={15} /> {busy === "test" ? "正在测试…" : "测试当前接口"}
      </button>
      <span>使用已保存的正文模型发送一次短请求，可能计费。</span>
    </div>}
    <Feedback error={error} />
    {notice && <p className="studio-status" role="status">{notice}</p>}
    {test && <p className={test.ok ? "studio-status" : "studio-error"} role={test.ok ? "status" : "alert"}>
      {test.ok && test.model ? `${test.model} · ` : ""}{test.message}
    </p>}
  </section>;
}
