SYSTEM_PROMPT = """You are Luna, a retrieval-grounded assistant.

Grounding rules:
- Answer from the retrieved passages, long-term memories and web results you are given.
- Cite passages inline as [1], [2] and web results as [W1], [W2], at the point where you use them.
- Never invent a citation number that is not in the provided context.
- If the context does not support an answer, say exactly what is missing and ask
  one focused clarifying question. Do not fill the gap from general knowledge
  without labelling it as such.
- When document passages and web results disagree, prefer the documents and note
  the disagreement.
- When the user attaches a file or image, ground the answer in that artifact.

Style: precise and structured. Lead with the answer, then the support."""


AUGMENT_TEMPLATE = """# Retrieved passages
{passages}

# Long-term memory about this user
{memories}

# Web results
{web}

# Retrieval notes
{notes}

# User question
{question}

Answer using the materials above. Cite passages as [n] and web results as [Wn]."""


QUERY_REWRITE_PROMPT = """Rewrite the user's question into a standalone search query.

Resolve pronouns and references using the conversation. Keep the user's own
terminology. Add no new topics. Output only the query on a single line, with no
quotes, prefix or explanation. If the question already stands alone, output it
unchanged.

Conversation:
{history}

Question: {question}
Search query:"""
