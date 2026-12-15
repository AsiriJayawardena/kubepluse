import { Breadcrumb, BreadcrumbItem } from '@carbon/react';
import { useEffect, type ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

export interface Crumb {
  label: string;
  to: string;
}

export interface PageHeaderProps {
  title: string;
  description?: ReactNode;
  /** Parent pages, outermost first; the current page is the title. */
  breadcrumbs?: readonly Crumb[];
  /** At most one primary (blue) button, plus ghost or tertiary secondary actions. */
  actions?: ReactNode;
  /** Document title, when it should differ from the heading. */
  documentTitle?: string;
}

/**
 * Page header (docs/specs/ui-design.md, "Layout"): breadcrumb, title in productive-heading-04,
 * an optional description and the actions on the right. Also sets the document title.
 */
export function PageHeader({ title, description, breadcrumbs, actions, documentTitle }: PageHeaderProps) {
  const docTitle = documentTitle ?? title;
  useEffect(() => {
    document.title = `${docTitle} · KubePulse`;
  }, [docTitle]);

  // A div, not <header>: the UI shell Header is the page's only banner landmark.
  return (
    <div className="kp-page__header">
      {breadcrumbs && breadcrumbs.length > 0 ? (
        <Breadcrumb noTrailingSlash className="kp-page__breadcrumb">
          {breadcrumbs.map((crumb) => (
            <BreadcrumbItem key={crumb.to}>
              <RouterLink to={crumb.to}>{crumb.label}</RouterLink>
            </BreadcrumbItem>
          ))}
        </Breadcrumb>
      ) : null}
      <div className="kp-page__heading-row">
        <div className="kp-page__heading">
          <h1 className="kp-page__title">{title}</h1>
          {description ? <p className="kp-page__description">{description}</p> : null}
        </div>
        {actions ? <div className="kp-page__actions">{actions}</div> : null}
      </div>
    </div>
  );
}
