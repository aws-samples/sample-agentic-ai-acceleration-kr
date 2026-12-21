# Cognito account provisioning

The stack creates an administrator-managed user pool and three empty groups. To onboard someone, use the Cognito console's **Create user** action. Use their email address as both their username and email attribute, select email delivery, and let Cognito generate a temporary password. The recipient must choose a new password on first sign-in. Assign the appropriate team group. Grant the `admin` group explicitly to named operators who need administrative access.

## Upgrading an existing pool

An older version of this stack created six accounts with a shared password. Removing the seeder leaves those accounts and their group memberships in the pool. The older pool configuration also allowed self-registration.

1. Restrict access to the BFF while retiring old credentials. Identify the deployed pool and app client using `make cognito-outputs` in the stack's account and region.
2. In that pool, globally sign out and disable each former seed account that exists. Their usernames are `alice`, `bob`, `charlie`, `dave`, `eve`, and `admin`, each with the suffix `@demo.local`. Remove their group memberships, especially the `admin` membership. Review other existing users and groups with the pool owner and retire unapproved accounts the same way.
3. Update the existing stack with `make cognito-deploy`. Verify that self-registration is disabled, the seeder resources are gone, and the retired accounts are still disabled. Recheck these settings and accounts after a stack rollback. Provision named replacement users using the instructions above, then verify the intended group assignments.
4. Keep BFF access restricted until previously issued ID tokens expire. The BFF verifies JWTs locally, so global sign-out and disabling an account stop future sessions but an already issued ID token can still pass verification through its expiry. Allow the longest applicable ID-token lifetime after disabling the accounts. The shipped app client uses one hour.
