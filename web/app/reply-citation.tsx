import type { Reply } from "../lib/tickets";

export function ReplyCitations({ citation, additional_citations = [] }: Pick<Reply, "citation" | "additional_citations">) {
  const citations = citation ? [citation, ...additional_citations] : additional_citations;
  return citations.map((citation) => (
    <figure className="reply-citation" key={`${citation.url}\n${citation.quote}`}>
      <blockquote>{citation.quote}</blockquote>
      <figcaption>
        <a href={citation.url} target="_blank" rel="noreferrer">
          Official TRTC documentation <span className="visually-hidden">(opens in a new tab)</span>
        </a>
      </figcaption>
    </figure>
  ));
}
