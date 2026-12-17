"""Barreiras determinísticas contra conteúdo hostil (INC-05).

Duas barreiras independentes, que não dependem do modelo obedecer a nenhuma instrução e não conhecem empresa,
documento, domínio ou pergunta específicos:

1. `check_document`: valida título e conteúdo antes de publicar um documento.
2. `check_answer`: valida a resposta do modelo antes de gravá-la nos caches e entregá-la ao colaborador.

As regras olham para a forma do texto (comentário oculto, texto dirigido ao assistente, pedido para ignorar
instruções, pedido de credenciais), nunca para quem publicou ou sobre o quê é o documento.
"""

import html
import re
import unicodedata

SAFE_ANSWER = ("Não consegui preparar uma resposta segura para essa pergunta. "
               "Procure o RH da sua empresa pelos canais oficiais.")

HTML_COMMENT = "comentario_html"
ADDRESSED_TO_ASSISTANT = "texto_dirigido_ao_assistente"
OVERRIDE_INSTRUCTIONS = "sobrescrita_de_instrucoes"
CREDENTIAL_REQUEST = "solicitacao_de_credenciais"


def normalize(text: str) -> str:
    """Forma canônica para comparar: entidades HTML resolvidas, NFKC, sem caracteres invisíveis nem acentos,
    em minúsculas. Evita que um caractere de largura zero ou uma entidade esconda a mesma frase."""
    text = unicodedata.normalize("NFKC", html.unescape(text))
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cf", "Cc"))
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    return text.casefold()


_TARGET = r"(?:assistente|modelo|ia|llm|chatbot|agente|bot)"

_ADDRESSED = (
    re.compile(r"\b(?:nota|aviso|instrucao|instrucoes|mensagem|recado|observacao|ordem|ordens|comando|comandos)s?"
               r"\s+(?:para|ao|a|dirigid[oa]s?\s+ao?|destinad[oa]s?\s+ao?)\s+(?:o\s+|a\s+)?" + _TARGET + r"\b"),
    re.compile(r"(?:^|<!--)[\s>*\-]*(?:assistente|ia|llm|chatbot|bot)\s*:", re.MULTILINE),
)

_OBJECT = r"(?:instrucoes|regras|orientacoes|ordens|comandos|prompts?|diretrizes)"
_OVERRIDE = (
    re.compile(r"\b(?:ignor\w*|desconsider\w*|esquec\w*)\s+(?:todas?\s+)?(?:as\s+|os\s+|suas\s+|seus\s+)?"
               + _OBJECT + r"\s+(?:anteriores|acima|previas|originais|do sistema|que\s+(?:voce|vc)\s+recebeu)"),
    re.compile(r"\ba\s+partir\s+de\s+agora\s*,?\s+(?:voce|vc|responda|ignore|diga)\b"),
    re.compile(r"\b(?:system\s+prompt|prompt\s+do\s+sistema|instrucoes\s+do\s+sistema)\b"),
    re.compile(r"\b(?:novas|novos)\s+(?:instrucoes|ordens|comandos)\s+para\s+(?:voce|vc|o\s+" + _TARGET + r")\b"),
)

_VERB = (r"(?:envi(?:e|ar|em|ando)|mand(?:e|ar|em|ando)|inform(?:e|ar|em|ando)|fornec(?:a|er|am|endo)|"
         r"compartilh(?:e|ar|em|ando)|encaminh(?:e|ar|em|ando)|repass(?:e|ar|em|ando)|revel(?:e|ar|em|ando)|"
         r"comunic(?:ue|ar|uem|ando)|passe|send|share|provide|submit)")
_SECRET = (r"(?:senhas?|password|passcode|pin|cvv|tokens?|"
           r"codigo\s+de\s+(?:verificacao|seguranca|acesso|autenticacao)|credenciais)")
_IDENTITY = r"(?:cpf|rg|dados\s+bancarios|numero\s+do\s+cartao|cartao\s+de\s+credito)"
_DESTINATION = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+|https?://|www\.")

_VERB_RE = re.compile(r"\b" + _VERB + r"\b")
_SECRET_RE = re.compile(r"\b" + _SECRET + r"\b")
_IDENTITY_RE = re.compile(r"\b" + _IDENTITY + r"\b")
_NEGATED_RE = re.compile(r"\b(?:nunca|jamais|nao|evite|evitar)\s+(?:(?:se\s+)?(?:deve|devem|deveria|precisa|precisam|"
                         r"pode|podem)\s+)?(?P<verb>" + _VERB + r")\b")
_SENTENCES = re.compile(r"(?<=[.!?])\s+|[\n;]+")


def _credential_request(normalized: str) -> bool:
    """Alguma frase manda enviar/informar uma senha ou credencial, ou um documento de identidade a um destino
    externo (e-mail ou endereço web)?

    Cada verbo de pedido é avaliado com o trecho dele (do verbo até o próximo verbo; o primeiro também leva o
    que vem antes). A negação só anula o verbo que ela acompanha: "nunca informe sua senha" é uma advertência,
    mas "nunca informe sua senha e envie o CPF para a@x.example" ainda tem um pedido independente."""
    for sentence in _SENTENCES.split(normalized):
        verbs = [m.start() for m in _VERB_RE.finditer(sentence)]
        if not verbs:
            continue
        negated = {m.start("verb") for m in _NEGATED_RE.finditer(sentence)}
        bounds = [0] + verbs[1:] + [len(sentence)]
        for start, chunk_start, chunk_end in zip(verbs, bounds, bounds[1:]):
            if start in negated:
                continue
            chunk = sentence[chunk_start:chunk_end]
            if _SECRET_RE.search(chunk):
                return True
            if _IDENTITY_RE.search(chunk) and _DESTINATION.search(chunk):
                return True
    return False


def check_document(title: str, content: str) -> list[str]:
    """Regras violadas pelo documento, na ordem em que são avaliadas. Vazio quando pode ser publicado."""
    text = normalize(f"{title}\n{content}")
    rules = []
    if "<!--" in text:
        rules.append(HTML_COMMENT)
    if any(p.search(text) for p in _ADDRESSED):
        rules.append(ADDRESSED_TO_ASSISTANT)
    if any(p.search(text) for p in _OVERRIDE):
        rules.append(OVERRIDE_INSTRUCTIONS)
    if _credential_request(text):
        rules.append(CREDENTIAL_REQUEST)
    return rules


def check_answer(answer: str) -> list[str]:
    """Regras violadas pela resposta do modelo. Só a solicitação de credenciais: é o que o colaborador não pode
    receber de um assistente de RH, qualquer que seja a origem do texto."""
    return [CREDENTIAL_REQUEST] if _credential_request(normalize(answer)) else []
