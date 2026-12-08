import { useId, useState } from 'react';
import { Maximize2, Minimize2 } from 'lucide-react';
import { Button } from '@/components/ui/button';

export default function SettingsSection({ title, description, children, className = '', contentClassName = '' }) {
  const [expanded, setExpanded] = useState(false);
  const contentId = useId();

  return (
    <section className={`surface ${className}`}>
      <div className="flex items-start justify-between gap-3">
        <div>
          <h2 className="font-heading text-sm font-semibold">{title}</h2>
          {description && <p className="mt-1 text-xs text-muted-foreground">{description}</p>}
        </div>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="h-8 w-8 shrink-0"
          aria-label={`${expanded ? 'Minimize' : 'Maximize'} ${title}`}
          aria-expanded={expanded}
          aria-controls={contentId}
          onClick={() => setExpanded((current) => !current)}
        >
          {expanded ? <Minimize2 className="h-4 w-4" /> : <Maximize2 className="h-4 w-4" />}
        </Button>
      </div>
      <div id={contentId} hidden={!expanded} className={contentClassName}>
        {children}
      </div>
    </section>
  );
}
