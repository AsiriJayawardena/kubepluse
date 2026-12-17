import { HeaderGlobalAction } from '@carbon/react';
import { Login, Logout } from '@carbon/icons-react';
import { useQueryClient } from '@tanstack/react-query';

import { openSignIn, signOut, useAuth } from '../../api/auth';

/**
 * Header action: "Sign in" opens the token dialog; once signed in it becomes "Sign out", which
 * clears the token from memory and localStorage (and, through the `storage` event, from other tabs).
 */
export function AuthMenu() {
  const { signedIn } = useAuth();
  const queryClient = useQueryClient();

  if (!signedIn) {
    return (
      <HeaderGlobalAction aria-label="Sign in" tooltipAlignment="end" onClick={openSignIn}>
        <Login size={20} />
      </HeaderGlobalAction>
    );
  }
  return (
    <HeaderGlobalAction
      aria-label="Sign out"
      tooltipAlignment="end"
      onClick={() => {
        signOut();
        void queryClient.invalidateQueries();
      }}
    >
      <Logout size={20} />
    </HeaderGlobalAction>
  );
}
