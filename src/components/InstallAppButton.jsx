import { useEffect, useState } from 'react';
import { Download } from 'lucide-react';

export default function InstallAppButton() {
  const [installPrompt, setInstallPrompt] = useState(null);
  const [isIos, setIsIos] = useState(false);
  const [isInstalled, setIsInstalled] = useState(false);
  const [showInstructions, setShowInstructions] = useState(false);
  const [installError, setInstallError] = useState('');

  useEffect(() => {
    const standalone = window.matchMedia('(display-mode: standalone)').matches;
    setIsInstalled(standalone);
    const appleMobile = /iphone|ipad|ipod/i.test(navigator.userAgent)
      || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    setIsIos(appleMobile && !standalone);

    const handleInstallPrompt = (event) => {
      event.preventDefault();
      setInstallPrompt(event);
    };
    const handleInstalled = () => {
      setIsInstalled(true);
      setInstallPrompt(null);
    };
    window.addEventListener('beforeinstallprompt', handleInstallPrompt);
    window.addEventListener('appinstalled', handleInstalled);
    return () => {
      window.removeEventListener('beforeinstallprompt', handleInstallPrompt);
      window.removeEventListener('appinstalled', handleInstalled);
    };
  }, []);

  if (isInstalled || (!installPrompt && !isIos && !installError)) return null;

  const install = async () => {
    if (!installPrompt) {
      setShowInstructions((visible) => !visible);
      return;
    }
    try {
      await installPrompt.prompt();
      const choice = await installPrompt.userChoice;
      if (choice.outcome === 'accepted') setIsInstalled(true);
      setInstallPrompt(null);
    } catch (error) {
      console.error('App installation prompt failed:', error);
      setInstallPrompt(null);
      setInstallError('Installation could not be started. Use your browser menu to install the portal.');
    }
  };

  return (
    <div>
      {(installPrompt || isIos) && (
        <button
          type="button"
          className="flex h-10 w-full items-center gap-2 rounded-md px-3 text-sm font-medium hover:bg-sidebar-accent hover:text-sidebar-accent-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onClick={install}
        >
          <Download className="h-4 w-4" />
          Install app
        </button>
      )}
      {isIos && showInstructions && (
        <p role="status" className="px-3 pb-2 text-xs leading-relaxed text-muted-foreground">
          In Safari, tap Share, then “Add to Home Screen”.
        </p>
      )}
      {installError && <p role="status" className="px-3 pb-2 text-xs leading-relaxed text-destructive">{installError}</p>}
    </div>
  );
}
