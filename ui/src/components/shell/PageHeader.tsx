import { useEffect, type ReactNode } from 'react';

export interface PageHeaderProps {
  title: string;
  description?: ReactNode;
  /** At most one primary (blue) button, plus ghost or tertiary secondary actions. */
  actions?: ReactNode;
}

/**
 * Page header (docs/specs/ui-design.md, "Layout"): title in productive-heading-04 and an optional
 * description. Phase 4 adds the breadcrumb and the actions area. Also sets the document title.
 */
export function PageHeader({ title, description, actions }: PageHeaderProps) {
  useEffect(() => {
    document.title = `${title} · KubePulse`;
  }, [title]);

  // A div, not <header>: the UI shell Header is the page's only banner landmark.
  return (
    <div className="kp-page__header">
      <h1 className="kp-page__title">{title}</h1>
      {description ? <p className="kp-page__description">{description}</p> : null}
      {actions}
    </div>
  );
}
