import type { GlossaryEntry } from "../../types/bookpack";

// Short editorial reading aids. The first form is the display headword, the
// others are searchable forms, not claims that all translations are equivalent.
const rows = `直观|Anschauung;Anschauungen;intuition;intuitions|康德用它指直接关涉对象的单一表象。人类直观依赖感性，别把它读成凭感觉猜测。
知性|Verstand;Verstandes;understanding;entendement;悟性|康德用它指借概念思维、作判断的能力。遇到「规则」一词，可查它如何统一给定的杂多。
理性|Vernunft;reason;raison|康德在狭义上把由原则寻求统一的能力称作理性。英语 reason 还可能指某个具体理由。
感性|Sinnlichkeit;sensibility;sensibilité|在康德那里，主体受对象影响而获得表象的接受能力。
表象|Vorstellung;Vorstellungen;representation;représentation|康德用作一个宽泛的属名，直观和概念都可归入其中。
概念|Begriff;Begriffe;Begriffen;Begriffs;concept;concepts|可通过共同标记关涉多个对象。在康德那里，概念与单一的直观相对。
范畴|Kategorie;Kategorien;category;categories;catégorie|康德所说的纯粹知性概念，例如因果性。读亚里士多德时须另查它在谓述中的角色。
判断|Urteil;Urteile;Urteilen;judgment;judgments;judgement;judgements;jugement|作出肯定或否定时，要分清判断的内容、形式和根据。康德还追问表象如何在判断中获得客观统一。
判断力|Urteilskraft;power of judgment;faculty of judgment|把特殊与普遍联系起来的能力。康德区分在给定规则下归摄和由特殊寻找规则。
先验的|transzendental;transzendentale;transzendentalen;transcendental;先验|康德在此追问先天认识对象的可能条件。留意与「先天的」「超验的」的区别。
超验的|transzendent;transcendent;超验|在康德对理性的批判中，常指越出可能经验界限的运用。
先天的|a priori;apriorisch;先天|认识的根据独立于经验。这里谈根据，不表示婴儿已经明确知道它。
后天的|a posteriori;后天|需要诉诸经验才能取得或证成。与先天的区分关乎认识根据。
经验|Erfahrung;Erfahrungen;experience;expérience|既可指亲历，也可指由知觉形成的对象认识。读康德时注意经验和单纯感觉之间的层次。
经验的|empirisch;empirical;empirique|就认识的来源而言，依赖经验材料。
分析判断|analytisches Urteil;analytic judgment;analytic judgement|按康德的典型例子，谓词概念已包含在主词概念中，分析使之明晰。
综合判断|synthetisches Urteil;synthetic judgment;synthetic judgement|按康德的典型例子，谓词为主词概念增添了仅靠分析无法取出的规定。
综合|Synthesis;synthèse|在康德那里，把不同表象结合起来并在一个认识中把握杂多的活动。
统觉|Apperzeption;apperception|意识到表象属于自己的自我意识。康德追问不同表象何以能够同属一个「我思」。
先验统觉|transzendentale Apperzeption;transcendental apperception|经验统一所要求的自我意识。它本身不能提供关于灵魂实体的直观。
想象力|Einbildungskraft;imagination|能够在对象缺席时表象对象。康德还讨论它怎样参与直观杂多的综合。
现象|Erscheinung;Erscheinungen;appearance;appearances;显象|康德语境中指在我们的直观条件下呈现的对象。不要直接等同于幻觉。
假象|Schein;illusion|某种看似客观有效的东西可能诱发错误判断。康德区分假象与作为经验对象的现象。
物自身|Ding an sich;Dinge an sich;thing in itself;thing-in-itself;自在之物|撇开人类感性直观的特定条件来考虑的事物。能否认识它与能否思考它须分开。
空间|Raum;space;espace|康德把空间视为外感官的形式。可追问它如何使外在并列成为可能。
时间|Zeit;time;temps|康德把时间视为内感官的形式。读论证时注意先后、同时和持续的区分。
理念|Idee;Ideen;idea;ideas;idée|康德的理性理念指向无条件者。英语 idea 在其他传统也可译为观念。
图式|Schema;Schemata;schematism;schema|康德借图式说明概念如何应用于直观。一般的作图规则与一幅特定图像有别。
因果性|Kausalität;causality;causalité;因果关系|关于原因与结果如何相联。时间上的先后本身尚不能证明因果关系。
必然性|Notwendigkeit;necessity;nécessité|在指定条件或可能性范围内不可能另样。要分清逻辑、自然或实践的必然。
可能性|Möglichkeit;possibility;possibilité|说某事可能，需说明依据的是无矛盾、经验条件还是行动能力。
自由|Freiheit;freedom;liberty;liberté|可涉及免受外在强制或自主决定行动。不同问题对应不同的自由概念。
自律|Autonomie;autonomy;autonomie|康德伦理学中，意志为自身立下普遍法则。任意选择还不足以构成自律。
义务|Pflicht;duty;devoir|康德把出于对法则的敬重而行动的必要性称作义务。合乎义务与出于义务有别。
定言命令|kategorischer Imperativ;categorical imperative;绝对命令|行动要求的有效性不以行动者追求某个特定目的为条件。
准则|Maxime;maxim;maxime|行动者据以行动的主观原则，可追问自己是否愿意让它成为普遍法则。
自在|an sich;in itself|黑格尔语境中常指尚未明确展开或自觉把握的规定。需结合与「自为」的关系来读。
自为|für sich;for itself;pour soi|常涉及某物明确地与自身相关。在黑格尔与萨特那里须分别考察。
扬弃|Aufhebung;aufheben;sublation;sublate|黑格尔利用德语词的双重意味，原有规定被取消，同时在新的关系中得到保留。
辩证法|Dialektik;dialectic;dialectics;dialectique|在黑格尔那里可追问一个规定如何因自身片面性转向别的规定。古希腊用法也涉及问答辨析。
精神|Geist;spirit;esprit|在黑格尔那里，它的展开涉及个人意识、社会制度和文化生活。具体译为心灵或精神须看论域。
承认|Anerkennung;recognition;reconnaissance|在黑格尔语境下，主体对自身的确证涉及其他主体如何对待它。
否定|Negation;négation|逻辑中可指否认一个命题。黑格尔的规定性否定还要求追问被否定的具体内容。
中介|Vermittlung;mediation;médiation|某物通过与他者的关系取得自身规定的过程。可追问表面的直接性省略了哪些环节。
异化|Entfremdung;alienation;aliénation|在马克思劳动分析中，劳动产品和活动可能作为陌生力量与劳动者相对立。
实践|Praxis;practice;πρᾶξις|可指行动本身，也可指改变现实的社会活动。亚里士多德对行动和制作有特定区分。
劳动|Arbeit;labour;labor;travail|在马克思的分析中，区分生产具体使用价值的劳动和作为价值实体的抽象劳动。
商品|Ware;commodity;marchandise|进入交换的劳动产品。读《资本论》开篇时区分使用价值与价值。
剩余价值|Mehrwert;surplus value;plus-value|在马克思那里，由劳动新创造的价值中超出劳动力价值的部分。
物化|Verdinglichung;reification;réification|人与人之间的社会关系呈现为物的属性或物之间的关系。
意识形态|Ideologie;ideology;idéologie|不同理论用它指观念体系或遮蔽社会关系的认识方式。先辨明作者是否带有批判意味。
现象学|Phänomenologie;phenomenology;phénoménologie|一种研究事物如何在经验中显现的进路。胡塞尔与黑格尔的同名用法有重要差异。
意向性|Intentionalität;intentionality;intentionnalité|意识总可以是关于某物的意识。这里的指向性也见于回忆、知觉，并不限于行动意图。
悬置|Epoché;ἐποχή;epochē;括号化|胡塞尔借此暂缓对世界存在的自然断定，以考察对象如何被给予。
生活世界|Lebenswelt;lifeworld;life-world;monde vécu|先于科学抽象、在日常实践中已被当作理所当然的经验世界。
此在|Dasein;being-there|海德格尔用以称呼那种在其存在中关切这一存在本身的存在者。
存在|Sein;being;être|海德格尔追问使存在者作为存在者可理解的存在。要留意与存在者的区分。
存在者|Seiendes;das Seiende;beings;étant|凡以某种方式存在的东西。海德格尔将它与存在本身区别开来。
在世存在|In-der-Welt-sein;being-in-the-world;在世界之中存在|海德格尔用这一整体结构刻画此在与其所熟悉的世界本已相联。
解释学|Hermeneutik;hermeneutics;herméneutique;诠释学|考察理解和解释何以可能，涉及部分与整体、解释者与传统之间的关系。
理解|Verstehen;understanding;compréhension|在解释学中，理解涉及解释者已有的期待以及这些期待如何被文本修正。
意识|Bewusstsein;Bewußtsein;consciousness;conscience|可以指体验的觉知或意识活动。法语 conscience 在伦理语境还可指良心。
实体|Substanz;substance;substantia;οὐσία;ousia|可指属性所依托的主体，也可指独立存在者。不同体系对独立性的要求并不相同。
本质|Wesen;essence;essentia|使某物成为其所是的规定。遇到 essence 时可比较作者如何处理存在与本质。
形式|Form;forme;εἶδος;eidos|在亚里士多德的质料与形式分析中，规定某物是什么的原则。
质料|Materie;matter;matière;ὕλη;hylē|在质形论中，相对于某种形式而言可接受这种规定的材料。
潜能|δύναμις;dynamis;potentiality;potentia|能够变化或实现某种状态的能力。亚里士多德将它与现实活动对举。
现实活动|ἐνέργεια;energeia;actuality;现实性|亚里士多德用来讨论能力的实际行使或某物的实现，与潜能相对。
逻各斯|λόγος;logos|在希腊文本中可指言说、论证、理性或比例。先看它与何种活动相联系。
德性|ἀρετή;aretē;virtue;virtus;美德|使某物能够出色完成其功能的优秀品质。在伦理学中常指稳定的品格。
幸福|εὐδαιμονία;eudaimonia;flourishing;happiness|亚里士多德关心整个人生如何过得好，德性活动是理解这一概念的关键。
实践智慧|φρόνησις;phronēsis;practical wisdom;明智|对具体处境中何为善、应当怎样行动作出恰当判断的能力。
知识|ἐπιστήμη;epistēmē;knowledge;知道;知|知道某个命题常要求它为真，但碰巧猜对是否算知道仍需论证。
意见|δόξα;doxa;opinion|在古希腊认识论中常与知识相对。一个意见即便碰巧为真，也可能缺乏说明其根据的能力。
信念|belief;beliefs;croyance;Überzeugung|把一个命题当作真的态度。是否持有信念、信念是否为真和有无根据是三个问题。
真理|Wahrheit;truth;vérité;veritas;ἀλήθεια|可问一个判断在什么条件下为真，也可问人如何知道它为真。两问不必有相同答案。
证成|justification;Rechtfertigung;辩护|说明接受一个信念何以有认识上的根据。证成的标准在不同理论中有争议。
理由|reason;reasons;Grund;raison|支持一个判断或行动的根据。解释某人为何这样做与说明他应当这样做可能不同。
怀疑|Zweifel;doubt;doute|暂缓或撤回对某个命题的确信。方法上的怀疑也可以服务于寻求确定性。
我思|cogito;ich denke;I think;je pense|笛卡尔借思维活动追问自身存在的确定性。康德另用「我思」讨论统觉统一。
归纳|induction;Induktion|由已观察事例推及未观察事例，结论通常超出前提保证的范围。
演绎|deduction;Deduktion|逻辑中由前提必然推出结论。康德的先验演绎还带有论证权利根据的意味。
必要条件|necessary condition;notwendige Bedingung;condition nécessaire|若 A 是 B 的必要条件，则没有 A 就没有 B。由 B 可以推出 A。
充分条件|sufficient condition;hinreichende Bedingung;condition suffisante|若 A 是 B 的充分条件，则有 A 就足以保证 B。由 A 可以推出 B。
命题|proposition;propositions;Satz|可以断定或否定、可讨论真假的内容。相同内容有时可用不同语言表达。
前提|premise;premises;Prämisse;prémisse|在论证中被用作支持另一判断的陈述。注意找出未明说却不可缺少的前提。
结论|conclusion;Schlussfolgerung|论证试图用理由支持的判断。它可以在下一段转为另一个论证的前提。
有效性|validity;Gültigkeit;validité|演绎论证有效，指不可能前提全真而结论为假。前提事实上是否为真仍须另查。
矛盾|contradiction;Widerspruch|在同一意义和条件下既肯定又否定一个命题。辩证法的用法要结合具体论证。
同一性|identity;Identität;identité|要分清两个描述指同一对象，还是两个对象仅仅具有相似的性质。
指称|reference;Referenz;Bedeutung|表达式所指向的对象或语义值。弗雷格的 Bedeutung 常译为指称，也有其他译法。
涵义|Sinn;sense;涵意|弗雷格用来说明对象如何被给出。指向同一对象的表达式仍可具有不同涵义。
语言游戏|Sprachspiel;language game;language-game|维特根斯坦借语言与行动交织的具体活动来考察表达式如何获得用法。
可错论|fallibilism;可误论|即使一个信念有良好根据，也仍有出错的可能。可错性与一无所知有别。
可靠性|reliability;可靠;reliable|认识论中可考察一种信念形成过程，在有关环境下多大程度上会产生真信念。一次碰巧正确还不能说明可靠。
认识论|epistemology;Erkenntnistheorie;épistémologie|研究知识的性质、来源、根据和限度。法语用法还常特别关注科学知识。
本体论|ontology;Ontologie;存在论|追问有什么存在，以及不同种类的存在者有何基本结构和关系。
形而上学|metaphysics;Metaphysik;métaphysique;形上学|考察存在、实体、因果等根本问题。不同作者对它的范围和方法有不同规定。
现象与物自身|appearances and things in themselves|阅读康德时，先辨明他是在区分考察事物的方式，还是在区分对象，再检查这两种读法各需什么文本依据。
学说|doctrine;Lehre|围绕某个问题形成的一组主张。理解学说时要分清它的核心论点和用来支持它的论据。
论点|thesis;These;thèse|作者想要读者接受的主张。它可能直到讨论末尾才明确出现。
论证|argument;Argumentation;argumentation|以若干理由支持一个结论。读时可分别标出结论和不可缺少的前提。
论据|grounds;supporting evidence|作者用来支持论点的材料或理由。材料真实仍需解释它如何支持结论。
证据|evidence;Beleg;preuve|能改变我们接受某项主张的理由强度的材料。同一证据可能与几种解释相容。
证明|proof;Beweis;démonstration|按可接受的规则从前提建立结论。应检查允许的前提和推理步骤。
假说|hypothesis;hypotheses;Hypothese;hypothèse|为说明某种现象而提出、有待检验的主张。先问什么发现会削弱它。
预设|presupposition;Voraussetzung;présupposition|一段话能够成立或被理解时已经假定的条件。作者可能没有明说。
推论|inference;inferences;Schluss;inférence|从一个或多个判断得出另一个判断。区分推理过程与所得结论。
蕴含|entailment;logical consequence;逻辑后承|若使前提为真的每种解释也使结论为真，就说前提在语义上蕴含结论。
等价|equivalence;Äquivalenz;équivalence|两个命题在给定条件下相互蕴含。只有一个方向通常不足以证明等价。
反例|counterexample;counterexamples;Gegenbeispiel;contre-exemple|满足命题的适用条件却不满足其断言的例子。反驳全称命题时一个真正的反例就够了。
反驳|refutation;Widerlegung;réfutation|提出理由说明某项主张或推理不能成立。推理失败不自动证明结论为假。
异议|objection;objections;Einwand|指出有待回答的困难。需辨明它质疑的是前提、推论还是适用范围。
让步|concession;Zugeständnis|作者暂且承认某一点，再说明即使如此，另一个结论也不必随之成立。
归谬法|reductio ad absurdum;reduction to absurdity;归谬|从暂时接受的假定推出不可接受的后果，借此质疑假定。检查推导还借用了哪些辅助条件。
循环论证|circular argument;circularity;Zirkelschluss|对一个结论的支持又直接或间接依赖该结论。要追踪理由之间的依赖关系。
乞题|begging the question;petitio principii;预取论题|把争议中的内容当作已被对方接受的依据，可能让论证失去说服力。
类比|analogy;Analogie;analogie|从已知的相似性推测另一个方面也相似。应检查相似之处与结论是否相关。
区分|distinction;Unterscheidung|将容易混用的概念分开。作者在概念上区分两者，未必主张它们在现实中可以独立存在。
定义|definition;Definition;définition|限定一个术语在某处如何使用。留意作者是在规定用法，还是在提出关于对象本质的看法。
歧义|ambiguity;Mehrdeutigkeit;ambiguïté|一个表达允许不同的理解。试着把每种读法明确写出再比较推论。
偷换概念|equivocation;Äquivokation|同一表达在论证中改变了含义，推论却依赖它前后同义。
论域|domain of discourse;universe of discourse|变量能够取值的对象范围。判断「所有」一词时先问它包括哪些对象。
量词|quantifier;quantifiers;Quantor|表示「所有」「至少一个」等范围的逻辑表达。多个量词的先后次序可能改变真假条件。
全称量词|universal quantifier;Allquantor|表示对论域中的每个对象都成立。否定全称断言通常只需给出一个例外。
存在量词|existential quantifier;Existenzquantor|表示至少有一个对象满足条件。它本身没有要求恰好一个。
作用域|scope;Skopus;辖域|运算符或量词约束的表达式范围。「并非所有」和「所有都不」的差别便涉及否定的作用域。
合取|conjunction;Konjunktion|经典命题逻辑中两个分句都真时为真的联结方式，常用「且」表示。
析取|disjunction;Disjunktion|通常表示至少一个分句为真。应检查上下文是否另外排除了二者同时为真。
逆命题|converse;Umkehrung|把条件句的前件与后件对换所得的命题。原命题为真不能保证逆命题为真。
逆否命题|contrapositive;Kontraposition|把条件句前后件互换并各自否定。经典逻辑中它与原条件句等价。
健全性|soundness;Stichhaltigkeit|就演绎论证而言，既要求推理有效，也要求前提为真。用于形式系统时需另辨含义。
一致性|consistency;Konsistenz;相容性|在经典逻辑中，一组陈述不能既推出某命题又推出其否定。
模态|modality;Modalität;modalité|标示可能、必然等成立方式。注意「必然」所修饰的是整个判断还是其中一部分。
偶然性|contingency;Zufälligkeit;contingence|一个事态成立却也可能不成立。可能性范围取决于所用的模态概念。
充分必要条件|necessary and sufficient condition;充要条件|若两个条件可互相推出，它们各自就是对方的充要条件。证明时需论证两个方向。
反事实条件句|counterfactual;counterfactual conditional;反事实|讨论实际没有发生的条件若成立会怎样。判断时要交代哪些背景条件保持不变。
悖论|paradox;Paradox;paradoxe|从看似可信的前提经看似可靠的推理得到难以接受的结论，迫使我们重查其中环节。
二难困境|dilemma;Dilemma;两难|两条看似穷尽可能的路径各有困难。先检查是否还有被忽略的第三种选择。
主体|Subjekt;subject;sujet|可以指认识或行动的承担者，在逻辑语境也可译为主词。先看与它相对的概念。
客体|Objekt;object;objet;对象|可以指认识所指向的东西。不同作者对对象是否独立于认识活动有不同看法。
主观性|subjectivity;Subjektivität;subjectivité|关乎主体的视角、经验或活动。主体参与形成经验，并不直接意味着任意。
客观性|objectivity;Objektivität;objectivité|可指独立于个人偏好、对不同主体有效或关乎对象本身。需要辨明作者采用哪项标准。
经验主义|empiricism;Empirismus;empirisme|强调经验在观念来源或知识证成中的地位。关于来源的主张与关于证成的主张可以分开。
理性主义|rationalism;Rationalismus;rationalisme|强调理性在获得某类知识中的独立作用。需说明所讨论的是哪些知识和哪种独立性。
怀疑论|skepticism;scepticism;Skeptizismus;scepticisme|质疑我们能否在某个范围内获得知识或充分根据。应辨别局部怀疑与普遍怀疑。
实在论|realism;Realismus;réalisme|关于某类对象或事实具有何种独立性的立场。读时先明确争论对象。
唯心论|idealism;Idealismus;idéalisme;观念论|一组强调心灵、观念或认识条件对实在具有重要作用的立场。各家对这种依赖的解释不同。
规范性|normativity;Normativität;normativité|涉及应当怎样判断或行动、何种标准具有约束力。描述常见行为仍需额外理由才能推出应当。
家族相似|Familienähnlichkeit;family resemblance;家族相似性|一组事例通过相互交叠的相似之处关联，不一定共享一项共同特征。`;

export interface Term { zh: string; forms: string[]; gloss: string }
export type Match = Term & { source: "个人词库" | "本书术语" | "星注简释"; book?: GlossaryEntry };
export const basics: Term[] = rows.split("\n").map(row => {
  const [zh, aliases, gloss] = row.split("|");
  return { zh, forms: aliases.split(";"), gloss };
});

export function normalize(text: string) {
  return text.normalize("NFKC").toLowerCase().replace(/\u00ad/g, "")
    .replace(/(\p{L})[-‐]\s*\n\s*(?=\p{L})/gu, "$1")
    .replace(/(\p{Script=Han})\s+(?=\p{Script=Han})/gu, "$1")
    .replace(/^[\s「『“‘"'(《【]+|[\s」』”’"'）)》】,，.。;；:：!?！？]+$/gu, "")
    .replace(/[\s‐‑–-]+/gu, " ").trim();
}

const bare = (s: string) => s.normalize("NFD").replace(/\p{M}/gu, "");
export function lookup(query: string, personal: Term[], book: GlossaryEntry[], exact = false): Match[] {
  const q = normalize(query);
  const splitForms = (raw: string) => {
    const parts = Array.from(new Set(raw.split(/\s*[/;；、]\s*/).map(s => s.trim()).filter(Boolean)));
    return parts.length ? parts : [raw];
  };
  const combined: Match[] = [
    ...personal.map(t => ({ ...t, source: "个人词库" as const })),
    ...book.map(b => ({ zh: b.standard_zh, forms: splitForms(b.original_term), gloss: b.book_specific_sense,
      source: "本书术语" as const, book: b })),
    ...basics.map(t => ({ ...t, source: "星注简释" as const })),
  ];
  if (!q) return exact ? [] : combined;
  const plain = bare(q);
  if (!plain) return [];
  return combined.map(term => {
    const forms = [term.zh, ...term.forms].map(normalize);
    const score = forms.includes(q) ? 0 : forms.some(s => bare(s) === plain) ? 1
      : exact ? 5 : forms.some(s => bare(s).startsWith(plain)) ? 2
      : forms.some(s => bare(s).includes(plain)) ? 3
      : term.book && normalize(term.gloss).includes(q) ? 4 : 5;
    return { term, score };
  }).filter(m => m.score < 5).sort((a,b) => a.score - b.score).map(m => m.term);
}
