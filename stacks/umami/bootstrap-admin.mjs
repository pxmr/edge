import { PrismaPg } from '@prisma/adapter-pg';
import { PrismaClient } from '../generated/prisma/client.js';

// The Prisma migration 01_init inserts this bcrypt hash for username "admin" (password "umami").
const DEFAULT_ADMIN_HASH =
  '$2b$10$BUli0c.muyCW1ErNJc3jL.vFRFtFJWrT8/GcR4A.sUdCznaXiqFXa';

if (!process.env.DATABASE_URL) {
  console.error('umami-bootstrap: DATABASE_URL is not set');
  process.exit(1);
}

const url = new URL(process.env.DATABASE_URL);
const prisma = new PrismaClient({
  adapter: new PrismaPg(
    { connectionString: url.toString() },
    { schema: url.searchParams.get('schema') },
  ),
});

try {
  await prisma.$executeRawUnsafe('CREATE EXTENSION IF NOT EXISTS pgcrypto');
  const rows = await prisma.$queryRawUnsafe(
    'SELECT password FROM "user" WHERE username = $1',
    'admin',
  );

  if (rows.length === 0) {
    console.log('umami-bootstrap: no admin user found; nothing to do');
  } else if (rows[0].password !== DEFAULT_ADMIN_HASH) {
    console.log('umami-bootstrap: admin password is already non-default');
  } else {
    const password = process.env.UMAMI_ADMIN_PASSWORD || '';
    if (password.length < 12 || password === 'umami') {
      console.error(
        'umami-bootstrap: admin still has the image default password; ' +
          'set UMAMI_ADMIN_PASSWORD (at least 12 characters, not "umami") and restart',
      );
      process.exitCode = 1;
    } else {
      const changed = await prisma.$executeRawUnsafe(
        'UPDATE "user" SET password = crypt($1, gen_salt(\'bf\', 10)) ' +
          'WHERE username = $2 AND password = $3',
        password,
        'admin',
        DEFAULT_ADMIN_HASH,
      );
      if (changed !== 1) {
        throw new Error(`expected to update 1 admin row, updated ${changed}`);
      }
      const check = await prisma.$queryRawUnsafe(
        'SELECT password = $1 AS still_default FROM "user" WHERE username = $2',
        DEFAULT_ADMIN_HASH,
        'admin',
      );
      if (!check.length || check[0].still_default) {
        throw new Error('admin password still matches the image default after update');
      }
      console.log('umami-bootstrap: replaced the default admin password');
    }
  }
} finally {
  await prisma.$disconnect();
}
