import type { ReactNode } from 'react';

export interface SectionProps {
  /** Element id, also the URL fragment (`#findings`). */
  id: string;
  title: string;
  description?: ReactNode;
  children: ReactNode;
  /** The heading takes focus from script (tabIndex -1): the target of an in-page action, such as a banner's. */
  focusableHeading?: boolean;
}

/** A titled region of a page, a landmark that screen readers can jump to. */
export function Section({ id, title, description, children, focusableHeading = false }: SectionProps) {
  const headingId = `${id}-heading`;
  return (
    <section id={id} className="kp-section" aria-labelledby={headingId}>
      <h2 id={headingId} className="kp-section__title" tabIndex={focusableHeading ? -1 : undefined}>
        {title}
      </h2>
      {description ? <p className="kp-section__description">{description}</p> : null}
      {children}
    </section>
  );
}
