import { useState } from "react";
import type { OcrEngine, OcrEngines, PageOcr } from "../../types/bookpack";
import { ChoiceHelp } from "../common/ChoiceHelp";

export const engineName = { vision: "Apple Vision", tesseract: "Tesseract" };
const languages: Record<string, string> = {
  auto: "自动识别", eng: "英文", chi_sim: "简体中文", chi_tra: "繁体中文", deu: "德文",
  deu_latf: "旧德文", fra: "法文", grc: "古希腊文", ell: "现代希腊文", lat: "拉丁文",
  jpn: "日文", kor: "韩文",
};
export const languageLabel = (id: string) => id.split("+").map(s=>languages[s] ?? s).join(" + ");

const scenarios = {
  general: ["常规书页", "Mac 可先试 Apple Vision 自动识别。Windows 或需要指定语种时，用 Tesseract 匹配原页语言。"],
  zh: ["中文或中英混排", "中文为主先试 Vision，或选 Tesseract 中文包。中英夹杂时可配合 eng，留意数字和否定词。"],
  en: ["英文", "英文正文可用 Tesseract 的 eng。遇到希腊文引语、德文变音符，单用英文包容易误读。"],
  de: ["现代德文", "用 deu 核对 ä、ö、ü、ß。英文引文较多时也可手选德英组合。"],
  old: ["德文长 ſ", "先试 deu_latf，对照 ſ、f、s 和旧拼写。样本里它比普通德语包少错，但 Waſſer 仍漏认了一个 ſ。"],
  grc: ["古希腊文", "优先用 grc。现代希腊文 ell 和英文包不能代替它。放大核对气符、重音和词尾。"],
  mix: ["中英德混排", "Mac 可先试 Vision。Tesseract 可用中文、英语和德语组合，检查切换语言处的漏字。"],
  layout: ["双栏或密集脚注", "先用能给出行框的引擎。逐栏核对读序，再数原图注号与转写条数。单字全对也可能把两栏读串。"],
} as const;
type Scenario = keyof typeof scenarios;
type Option = { engine: OcrEngine; language: string };
type Props = {
  engines: OcrEngines; engine?: OcrEngine; language: string; bookLanguage?: string; native: boolean;
  record?: PageOcr | null; pending: boolean; choose: (engine: OcrEngine, language: string) => void;
};

function suggest(scene: Scenario, available: OcrEngines, current: string, lang: string): Option | undefined {
  const vision = available.vision?.includes("auto");
  const tess = available.tesseract ?? [];
  const traditional = current.includes("chi_tra") || (!tess.includes("chi_sim") && tess.includes("chi_tra"));
  const chinese = traditional ? "chi_tra" : "chi_sim";
  if (vision && ["general", "zh", "mix", "layout"].includes(scene)) return {engine:"vision",language:"auto"};
  const preferred = {en:["eng"],de:["deu"],old:["deu_latf"],grc:["grc"],
    zh:[chinese+"+eng",chinese],mix:[chinese+"+eng+deu"]};
  const choices = scene==="general" || scene==="layout" ?
    [({zh:chinese,en:"eng",de:"deu",fr:"fra"} as Record<string,string>)[lang]] : preferred[scene];
  const language = choices.find(s=>s && tess.includes(s));
  return language ? {engine:"tesseract",language} : undefined;
}

function OcrGuide({engines, engine, language, record, native, pending, bookLanguage, choose, close}: Props & {close:()=>void}) {
  const initial: Scenario = language==="grc" ? "grc" : language==="deu_latf" ? "old" :
    bookLanguage==="de" || bookLanguage==="zh" ? bookLanguage : "general";
  const [scene,setScene] = useState<Scenario>(initial);
  const pick=suggest(scene,engines,engine==="tesseract" ? language : "",bookLanguage ?? "");
  const same=pick?.engine===engine && pick?.language===language;
  const missing={de:"deu",grc:"grc",old:"deu_latf",zh:"chi_sim 或 chi_tra",en:"eng",
    mix:"chi_sim 或 chi_tra，以及 eng 和 deu",layout:"原页语种",general:"原页语种"}[scene];
  return <>
    <p>{native ? "本页有文字层。先尝试直接划词，出现乱码、漏字再识别。" :
      record?.corrected ? "本页已有人工校订。可对照原图复查，重识别会另存候选。" :
      record?.quality==="low" ? "本页置信度低。先确认语种或改用另一引擎，校订后再用于提问或翻译。" :
      "先用一张有代表性的页面试读。正文、脚注和特殊字符都可用，再处理全书。"}</p>
    <div className="flex flex-wrap gap-2" role="group" aria-label="书页类型">
      {(Object.keys(scenarios) as Scenario[]).map(id=>
        <button type="button" key={id} aria-pressed={scene===id} onClick={()=>setScene(id)}
          className={"text-xs cursor-pointer border px-2.5 py-1.5 rounded-sm "+(scene===id ?
            "bg-[var(--border-heavy)] text-[var(--bg-canvas)]" : "border-[var(--border-hairline)]")}>
          {scenarios[id][0]}
        </button>)}
    </div>
    <div aria-live="polite" className="space-y-2 border-l-2 border-[var(--accent-gold)] pl-3">
      <p>{scenarios[scene][1]}</p>
      {pick ? <>
        <p className="font-medium">{same ? "已选" : "建议先试"} · {engineName[pick.engine]} · {languageLabel(pick.language)}</p>
        {!same && <button type="button" disabled={pending}
          className="text-xs underline cursor-pointer text-[var(--accent-gold)]"
          onClick={()=>{choose(pick.engine,pick.language);close();}}>选用此组合</button>}
      </> : engines.tesseract?.length && (scene==="general" || scene==="layout") ?
        <p className="text-xs">本机有 Tesseract。请按实际书页选择上方语种，勿根据界面语言判断原文。</p>
      : <p className="text-xs text-[var(--accent-vermilion)]">
        {engines.tesseract?.length ? "未检测到适配组合，请核对 Tesseract 语言包" : "未检测到 Tesseract，可按需准备引擎与语言包"}（{missing}）。
        可先对照原图手动记录，稍后重新检测。
      </p>}
    </div>
    <p className="text-xs text-[var(--text-secondary)]">选用只更新本书当前会话的选项，供下一次单页或整本任务使用。不会开始识别、下载模型或更改运行中的任务。</p>
    <details open={scene==="old" || scene==="grc" || scene==="layout"} key={scene} className="text-xs">
      <summary className="cursor-pointer font-medium">PaddleOCR-VL 1.8 · 仅评测（支持按可选裁片插件接入）</summary>
      <p className="mt-2">可作为疑难字形的第二阶段裁片精读参考。小样本与真实 1794/1832 哥特体中，基于第一阶段行框裁剪可保留长 ſ 拼写语义与希腊重音；整页直跑会把双栏读串且默认 Markdown 会省略脚注。可通过「裁片精读」面板按可选外部侧车插件调用，默认基础包不内置，绝不自动覆盖人工校订。</p>
      <p className="mt-2">另测的 PP-OCRv5 在中外混排样本中保留了行框，但长 ſ 和古希腊文有误读。两个评测引擎均未内置。</p>
    </details>
  </>;
}

export function OcrAdvice(props: Props) {
  return <ChoiceHelp title="识别引擎怎么选">{close=><OcrGuide {...props} close={close}/>}</ChoiceHelp>;
}
