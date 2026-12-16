CREATE TABLE `eli_accounts` (
	`owner` text PRIMARY KEY NOT NULL,
	`joined` integer NOT NULL,
	`stripe` text,
	`plan` text DEFAULT 'free' NOT NULL,
	`checked` integer DEFAULT 0 NOT NULL
);
--> statement-breakpoint
CREATE UNIQUE INDEX `eli_accounts_stripe_unique` ON `eli_accounts` (`stripe`);--> statement-breakpoint
CREATE TABLE `eli_projects` (
	`id` text PRIMARY KEY NOT NULL,
	`owner` text NOT NULL,
	`name` text NOT NULL,
	`revision` integer NOT NULL,
	`location` text NOT NULL,
	`bytes` integer NOT NULL,
	`tracks` integer NOT NULL,
	`updated` integer NOT NULL,
	FOREIGN KEY (`owner`) REFERENCES `eli_accounts`(`owner`) ON UPDATE no action ON DELETE no action
);
--> statement-breakpoint
CREATE INDEX `eli_user_projects` ON `eli_projects` (`owner`,`updated`);