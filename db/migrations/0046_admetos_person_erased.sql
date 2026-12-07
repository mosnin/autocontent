-- 0046: Admetos person.erased (com.admetos.accounts.person.erased, ADR 0020).
--
--   users.erased_at   set when Admetos said the person deleted their account.
--                     The row keeps its id and its work; the email becomes an
--                     unroutable address, and no later sign-in, session or
--                     token reaches it.

alter table users add column if not exists erased_at timestamptz;
