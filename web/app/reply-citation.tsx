import type { Reply } from "../lib/tickets";

export function ReplyCitation({ citation }: { citation: Reply["citation"] }) {
  if (!citation) return null;
  return (
    <figure className="reply-citation">
      <blockquote>{citation.quote}</blockquote>
      <figcaption>
        <a href={citation.url} target="_blank" rel="noreferrer">
          Official TRTC documentation <span className="visually-hidden">(opens in a new tab)</span>
        </a>
      </figcaption>
    </figure>
  );
}
