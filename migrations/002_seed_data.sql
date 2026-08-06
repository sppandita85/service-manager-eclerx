-- 002_seed_data.sql — knowledge base and inbound request queue.
--
-- Idempotent: both inserts key off the natural unique column (issue_code /
-- request_ref) with ON CONFLICT DO NOTHING, so re-running neither errors nor
-- duplicates. It also deliberately does NOT update existing rows — a re-run must
-- not stomp on a request whose status the manager has since changed.
--
-- The request bodies are written the way customers actually write. They do not
-- reuse the issue wording, so the keyword search in queries.search_issues is
-- genuinely exercised rather than matching on copied text.

-- ---------------------------------------------------------------------------
-- Knowledge base: 30 issues, five per category.
-- ---------------------------------------------------------------------------
INSERT INTO issues_resolutions
    (issue_code, category, issue_title, issue_description, symptoms,
     resolution_steps, severity, avg_resolution_minutes, keywords)
VALUES

-- --- Network ---------------------------------------------------------------
('NET-001', 'Network', 'VPN disconnects repeatedly after a few minutes',
 'The corporate VPN client establishes a tunnel but drops it within two to ten minutes, usually when the client roams between wireless access points or when an idle timer fires on the concentrator.',
 'vpn keeps dropping, disconnected from vpn, tunnel drops every few minutes, have to reconnect constantly, vpn unstable on wifi',
 E'1. Confirm the client is on VPN client 7.2 or later; older builds mishandle access-point roaming.\n2. In client settings enable "Reconnect on network change" and set MTU to 1350.\n3. Switch the tunnel protocol from IKEv2 to SSL/TLS to survive NAT rebinding.\n4. On the concentrator raise the idle timeout for the user group from 5 to 30 minutes.\n5. Have the user reconnect and hold the tunnel for 15 minutes to confirm stability.',
 'High', 45, ARRAY['vpn','disconnect','tunnel','drop','reconnect','wifi','roaming','timeout']),

('NET-002', 'Network', 'Slow wireless network in the office',
 'Wireless throughput on the office network falls well below the wired baseline, most often from access-point channel overlap on the 2.4GHz band or too many clients associated to a single AP.',
 'internet is really slow, wifi crawling, pages take forever to load, everything slow since morning, speed test much lower than usual',
 E'1. Run a speed test on wired ethernet to isolate wireless from the upstream circuit.\n2. In the AP controller check client count per radio; rebalance if any AP exceeds 40 clients.\n3. Scan for channel overlap on 2.4GHz and pin the AP to channel 1, 6 or 11.\n4. Enable band steering so capable clients move to 5GHz.\n5. Re-test throughput from the affected desk and record the before/after figures.',
 'Medium', 60, ARRAY['slow','wifi','wireless','network','throughput','bandwidth','speed','internet']),

('NET-003', 'Network', 'DNS resolution failure for internal hostnames',
 'Internal hostnames fail to resolve while public internet sites work normally, typically because the client is using a public DNS resolver instead of the internal one, or the search domain suffix is missing.',
 'cannot reach internal site by name, server not found, works if I type the IP address, intranet will not open but google does',
 E'1. Run nslookup against the internal hostname and note which resolver answered.\n2. Confirm the adapter DNS servers are the internal resolvers, not 8.8.8.8 or 1.1.1.1.\n3. Add the internal DNS suffix to the connection-specific search list.\n4. Flush the local resolver cache and retry the hostname.\n5. If the record is genuinely absent, raise a DNS record request with the network team.',
 'High', 30, ARRAY['dns','resolution','hostname','intranet','resolver','name','lookup','internal']),

('NET-004', 'Network', 'Poor VoIP call quality with choppy audio',
 'Voice calls suffer dropouts, robotic audio or one-way audio, caused by jitter and packet loss on the path, or by QoS markings being stripped between the handset and the gateway.',
 'calls keep breaking up, people cannot hear me, robotic sounding audio, call drops mid sentence, echo on every call',
 E'1. Capture a 5-minute call quality report and read the jitter and packet-loss figures.\n2. If jitter exceeds 30ms, trace the path and identify the congested hop.\n3. Verify DSCP EF markings survive end to end; re-apply the QoS policy on the access switch if stripped.\n4. Move the handset off any shared uplink with bulk file transfer traffic.\n5. Place three test calls and confirm jitter is below 20ms.',
 'High', 50, ARRAY['voip','call','audio','jitter','choppy','quality','phone','packet','loss']),

('NET-005', 'Network', 'Firewall blocking an application port',
 'An application cannot open its outbound connection because the required destination port is not permitted by the perimeter firewall policy.',
 'application cannot connect to server, connection timed out, works from home but not in the office, blocked at the office network',
 E'1. Identify the destination host and port from the application documentation or a packet capture.\n2. Test reachability with a port check from the affected subnet.\n3. Confirm against the firewall policy whether the port is denied or simply unmatched.\n4. Raise a firewall change request naming source subnet, destination and port, with business justification.\n5. After the change window, re-test and confirm the application connects.',
 'Medium', 90, ARRAY['firewall','port','blocked','connection','timeout','policy','outbound']),

-- --- Billing ---------------------------------------------------------------
('BIL-001', 'Billing', 'Customer charged twice for the same invoice',
 'A duplicate payment is captured against a single invoice, usually when the payment page is submitted twice or a retry fires after an authorisation that actually succeeded.',
 'charged twice, two payments on my statement, double billed, same amount taken twice, duplicate transaction on my card',
 E'1. Pull the payment records for the invoice and confirm two distinct capture references exist.\n2. Verify both settled rather than one being an uncaptured authorisation hold.\n3. Raise a refund for the later capture through the payment gateway.\n4. Annotate the invoice with the refund reference and the reason code.\n5. Email the customer the refund confirmation and the expected 5-7 working day credit window.',
 'High', 40, ARRAY['duplicate','charge','twice','payment','refund','billing','double','invoice']),

('BIL-002', 'Billing', 'Monthly invoice not received by email',
 'The billing run generated the invoice but delivery failed, most often due to a stale billing contact address or the message being quarantined by the recipient mail gateway.',
 'never got my invoice, no bill this month, cannot find the invoice email, stopped receiving statements',
 E'1. Confirm in the billing system that the invoice was generated and its delivery status.\n2. Check the billing contact email on the account for typos or a departed employee.\n3. Review the mail gateway log for a bounce or quarantine event on that message.\n4. Correct the contact address and re-send the invoice from the billing system.\n5. Ask the customer to confirm receipt and to allowlist the billing sender domain.',
 'Medium', 25, ARRAY['invoice','bill','not received','email','statement','delivery','missing']),

('BIL-003', 'Billing', 'Payment card declined at renewal',
 'An automatic renewal fails because the stored card is expired, over its limit, or blocked by the issuer for a cross-border transaction.',
 'my payment failed, card was declined, renewal did not go through, subscription lapsed because payment failed',
 E'1. Read the gateway decline code and map it to the issuer reason.\n2. If the card is expired, ask the customer to update the stored payment method through the portal.\n3. For issuer blocks, advise the customer to authorise the merchant with their bank, then retry.\n4. Re-run the payment manually once the customer confirms.\n5. Reinstate the subscription and confirm the next billing date.',
 'High', 30, ARRAY['card','declined','payment','failed','renewal','subscription','gateway','expired']),

('BIL-004', 'Billing', 'Unexpected overage charge on the monthly bill',
 'The bill includes usage charges above the plan allowance. Either genuine consumption exceeded the bundle, or a metering job double-counted a usage window.',
 'bill is much higher than usual, what is this extra charge, did not expect these fees, usage charges I do not recognise',
 E'1. Produce the usage breakdown for the billing period and compare it against the plan allowance.\n2. Check the metering job log for duplicate ingestion of any usage window.\n3. If duplication is confirmed, issue a credit note for the over-counted portion.\n4. If usage is genuine, walk the customer through the breakdown and offer a higher-allowance plan.\n5. Set a usage alert at 80 percent of allowance to prevent recurrence.',
 'Medium', 55, ARRAY['overage','charge','bill','usage','unexpected','high','allowance','fees']),

('BIL-005', 'Billing', 'Approved refund has not reached the customer account',
 'A refund is approved and issued in the gateway but the customer has not yet seen the credit, normally because the issuing bank has not posted it within its own settlement window.',
 'still waiting for my refund, refund not showing on my statement, was told I would be refunded weeks ago, money has not come back',
 E'1. Confirm the refund reference and its status in the payment gateway.\n2. Check the issue date against the issuer posting window, typically 5-10 working days.\n3. If beyond the window, request a refund trace from the gateway with the acquirer reference number.\n4. Send the customer the acquirer reference so their bank can locate the credit.\n5. Follow up after 3 working days until the customer confirms the credit posted.',
 'Medium', 35, ARRAY['refund','not received','credit','statement','pending','money','back']),

-- --- Access ----------------------------------------------------------------
('ACC-001', 'Access', 'Account locked after repeated failed sign-in attempts',
 'The directory lockout policy disables an account after five consecutive failed attempts. A stale cached credential on a phone or mapped drive commonly triggers this without the user typing anything.',
 'account is locked, cannot get in, says my account has been locked out, keeps locking every morning',
 E'1. Confirm the lockout in the directory and read the lockout source workstation from the event log.\n2. If the source is a mobile device or mapped drive, clear the stale cached credential there first.\n3. Unlock the account.\n4. Have the user sign in from the primary workstation to confirm.\n5. If lockouts recur daily, audit saved credentials across the user devices.',
 'High', 20, ARRAY['locked','lockout','account','failed','signin','login','attempts','unlock']),

('ACC-002', 'Access', 'Multi-factor authentication device lost or replaced',
 'The user no longer holds the enrolled MFA device, so the second factor cannot be satisfied and sign-in cannot complete.',
 'lost my phone and cannot log in, new phone and the authenticator is gone, no longer get the verification code, cannot approve the prompt',
 E'1. Verify the user identity out of band, by video call or through their line manager.\n2. Revoke the enrolment bound to the lost device.\n3. Issue a single-use temporary access pass valid for 60 minutes.\n4. Walk the user through enrolling the authenticator on the replacement device.\n5. Confirm a successful challenge and advise the user to register a backup method.',
 'Critical', 25, ARRAY['mfa','authenticator','device','lost','phone','verification','code','2fa','token']),

('ACC-003', 'Access', 'Password reset email never arrives',
 'The self-service reset is triggered but the message does not reach the user, usually because it went to a secondary address on file, or was held by a spam filter.',
 'reset link never came, requested a new password and got nothing, no email from the reset page, tried resetting several times',
 E'1. Confirm in the identity provider log that the reset message was generated and accepted for delivery.\n2. Check which address it targeted; users frequently have a stale secondary on file.\n3. Ask the user to search their junk and quarantine folders for the sender.\n4. If genuinely undelivered, issue an administrative reset and hand the temporary password over a verified channel.\n5. Correct the address on file so self-service works next time.',
 'Medium', 20, ARRAY['password','reset','email','link','not received','forgot','recovery']),

('ACC-004', 'Access', 'Single sign-on redirect loop on login',
 'The browser bounces endlessly between the application and the identity provider, typically from a clock skew on the service provider or a stale session cookie carrying an expired assertion.',
 'page keeps refreshing and never logs in, redirect loop, it just spins forever at the login screen, bounces back to the sign in page',
 E'1. Reproduce with a browser trace and confirm the repeated redirects between SP and IdP.\n2. Clear the session cookies for both the application and identity provider domains.\n3. Check the service provider host clock; skew beyond 5 minutes invalidates the assertion.\n4. Confirm the SAML signing certificate on the SP is current and matches the IdP metadata.\n5. Retry sign-in in a clean private window to confirm the loop is broken.',
 'High', 45, ARRAY['sso','redirect','loop','login','saml','session','cookie','signin']),

('ACC-005', 'Access', 'Permission denied on a shared folder',
 'A user cannot open a shared location because their group membership does not grant the required rights, or because a recently applied inheritance break removed them.',
 'access denied on the shared drive, cannot open the team folder, permission error when I click the link, used to have access and now I do not',
 E'1. Confirm the exact path and the error text the user sees.\n2. Read the effective permissions for the user on that path.\n3. Compare the current access control list against the inheritance parent to spot a recent break.\n4. Add the user to the correct access group rather than granting a direct individual permission.\n5. Have the user sign out and back in so the new group token is issued, then confirm access.',
 'Medium', 30, ARRAY['permission','denied','access','shared','folder','drive','rights','group']),

-- --- Hardware --------------------------------------------------------------
('HDW-001', 'Hardware', 'Laptop will not power on',
 'The machine shows no response to the power button. Most cases are a depleted battery with a failed charger, or a power-state latch that needs draining.',
 'laptop is completely dead, nothing happens when I press power, no lights at all, will not switch on',
 E'1. Confirm the charger LED illuminates and the barrel or USB-C connector is fully seated.\n2. Try a known-good charger and a different wall outlet.\n3. Drain residual power: disconnect the charger, hold the power button 30 seconds, reconnect and retry.\n4. Watch for the keyboard backlight or fan on press to distinguish a dead board from a blank display.\n5. If there is still no response, book a depot repair and issue a loan device.',
 'Critical', 40, ARRAY['laptop','power','dead','not turning on','battery','charger','boot']),

('HDW-002', 'Hardware', 'Network printer shows as offline',
 'The print queue reports the device offline although the printer itself is powered and ready, usually because its DHCP lease changed and the queue still points at the old address.',
 'printer says offline, nothing comes out when I print, jobs just sit in the queue, cannot print anything today',
 E'1. Print the printer configuration page from its own panel and note the current IP address.\n2. Compare it with the port address configured on the print queue.\n3. If they differ, update the port or repoint the queue to the printer hostname.\n4. Reserve the address in DHCP so the lease no longer moves.\n5. Clear the stuck queue, restart the spooler, and send a test page.',
 'Medium', 30, ARRAY['printer','offline','print','queue','spooler','jobs','printing']),

('HDW-003', 'Hardware', 'Docking station does not drive external monitors',
 'Displays connected through the dock stay blank while the built-in screen works, generally a firmware mismatch on the dock or an alternate-mode negotiation failure on the USB-C link.',
 'monitors not working through the dock, external screens blank, only the laptop screen works, docking station not detecting displays',
 E'1. Confirm the dock is on its own power supply rather than bus power alone.\n2. Reseat the USB-C cable at both ends and try the second port on the dock.\n3. Update the dock firmware and the laptop graphics driver to the current release.\n4. Power-cycle the dock: unplug power for 30 seconds and reconnect.\n5. Verify both displays are detected and set the intended arrangement.',
 'Medium', 35, ARRAY['dock','docking','monitor','display','external','screen','usb-c','blank']),

('HDW-004', 'Hardware', 'Laptop battery drains within an hour',
 'Runtime has fallen far below the expected working day, either from natural cell wear past its cycle rating or from a background process holding the CPU awake.',
 'battery lasts no time at all, have to keep it plugged in, drains really fast, cannot work without the charger anymore',
 E'1. Generate a battery health report and compare full-charge capacity against design capacity.\n2. If health is below 70 percent, the cell is worn and needs replacement.\n3. If health is good, review the energy report for a process holding high CPU or preventing sleep.\n4. Update the power management firmware and set the balanced power profile.\n5. Re-measure runtime over a normal working day and confirm improvement.',
 'Low', 45, ARRAY['battery','drain','charge','power','runtime','laptop','fast']),

('HDW-005', 'Hardware', 'Several keyboard keys stop responding',
 'A contiguous cluster of keys stops registering, typically after a liquid spill or from debris under the membrane; a whole-row failure instead points at the ribbon connector.',
 'some keys do not work, keyboard partly dead, certain letters do not type, spilled something on my keyboard',
 E'1. Test the same keys in an on-screen keyboard to separate hardware from a layout or driver fault.\n2. Confirm the input language has not changed, which mimics dead keys.\n3. Attach an external keyboard to verify the rest of the system is healthy.\n4. If a spill occurred, stop using the machine and book a service inspection to prevent board corrosion.\n5. Arrange keyboard replacement and provide an external keyboard in the interim.',
 'Medium', 40, ARRAY['keyboard','keys','not working','typing','unresponsive','spill','letters']),

-- --- Software --------------------------------------------------------------
('SFW-001', 'Software', 'Desktop application crashes immediately on launch',
 'The application exits within seconds of starting, most often from a corrupt user profile cache or a version mismatch left by a partial update.',
 'app closes as soon as I open it, crashes straight away, will not stay open, opens then disappears',
 E'1. Read the crash entry in the application event log and note the faulting module.\n2. Rename the user profile cache directory so the application rebuilds it on next start.\n3. If the fault names a shared library, repair the installation from the software portal.\n4. Where a partial update is indicated, uninstall and reinstall the current release.\n5. Launch twice in succession to confirm the fix holds.',
 'High', 40, ARRAY['crash','application','launch','closes','startup','app','quits','error']),

('SFW-002', 'Software', 'Software update stuck part-way through installation',
 'An update halts at a fixed percentage and neither completes nor rolls back, usually a lock held by a running instance or insufficient free disk space.',
 'update has been stuck for hours, installation not progressing, frozen at 40 percent, cannot cancel the update',
 E'1. Confirm at least 10GB free on the system volume; updates stall silently without headroom.\n2. Close every instance of the application and any helper process still holding a file lock.\n3. Cancel the update and clear the update cache directory.\n4. Re-run the update from the software portal with the machine on mains power and wired network.\n5. Verify the installed version matches the target release.',
 'Medium', 50, ARRAY['update','stuck','installation','install','frozen','progress','upgrade']),

('SFW-003', 'Software', 'Spreadsheet file reports corruption when opened',
 'The file fails to open with a corruption warning, commonly after being saved directly to a network share over an unstable link, or by two people editing without co-authoring.',
 'file will not open, says the file is corrupt, cannot open my spreadsheet, error opening the workbook',
 E'1. Attempt Open and Repair from the application file dialog before anything else.\n2. If that fails, restore the last good version from the file history on the share.\n3. Check whether the file was saved directly to a network path over a weak link, which truncates writes.\n4. Recover content by importing the raw data into a fresh workbook.\n5. Advise saving locally and syncing, rather than editing directly on the share.',
 'High', 45, ARRAY['file','corrupt','spreadsheet','excel','open','workbook','damaged','recover']),

('SFW-004', 'Software', 'Email client stopped synchronising new mail',
 'The mailbox shows no new messages in the client although webmail does, generally a stalled sync token or a local cache index that has grown past its limit.',
 'not getting new emails, mail is not updating, webmail shows messages the app does not, inbox stuck on yesterday',
 E'1. Confirm the messages are present in webmail, which isolates the client from the mail service.\n2. Check the client account status for an authentication or certificate warning.\n3. Repair the account so the client requests a fresh sync token.\n4. If the local cache exceeds its supported size, rebuild it and let the mailbox re-download.\n5. Send a test message and confirm it arrives in the client within a minute.',
 'High', 40, ARRAY['email','sync','mail','not updating','inbox','outlook','messages','client']),

('SFW-005', 'Software', 'Application reports the licence has expired',
 'The product blocks use with an expiry notice, either because the assigned licence was reclaimed during a reallocation or because the machine cannot reach the licence server.',
 'says my licence has expired, cannot use the software anymore, licence error on opening, asks me to activate',
 E'1. Confirm in the licence portal whether an entitlement is still assigned to the user.\n2. If it was reclaimed during reallocation, reassign one from the available pool.\n3. If assigned, check the machine can reach the licence server; VPN is required off-site.\n4. Force a licence refresh from the application account panel.\n5. Restart the application and confirm the expiry notice is gone.',
 'Medium', 30, ARRAY['licence','license','expired','activation','entitlement','subscription','activate']),

-- --- Data ------------------------------------------------------------------
('DAT-001', 'Data', 'Dashboard report showing yesterday data',
 'A report renders successfully but the figures are stale, because the overnight extract job failed or the cached dataset was not invalidated after the load.',
 'numbers look wrong, report is out of date, figures have not moved since yesterday, dashboard not refreshing',
 E'1. Read the last successful run timestamp on the source dataset.\n2. Check the overnight extract job log for a failure or an overrun past the reporting window.\n3. Re-run the extract for the missed window and monitor it to completion.\n4. Invalidate the report cache so the next render reads the new data.\n5. Confirm with the requester that the figures now match the source system.',
 'High', 60, ARRAY['report','stale','data','refresh','dashboard','outdated','figures','extract']),

('DAT-002', 'Data', 'CSV export contains fewer rows than the screen',
 'An export returns a subset of the records visible in the interface, normally because an active filter carried into the export or a row cap was applied silently.',
 'export is missing records, downloaded file has fewer rows, csv does not match what I see, some data did not come through',
 E'1. Note the row count on screen and in the exported file, and the exact difference.\n2. Confirm whether a filter or saved view was active at export time.\n3. Check whether the export hit the configured row cap for the report type.\n4. Re-run the export with filters cleared, or in batches under the cap.\n5. Reconcile the counts with the requester before closing.',
 'Medium', 35, ARRAY['export','csv','missing','rows','download','records','data','incomplete']),

('DAT-003', 'Data', 'Duplicate customer records in the CRM',
 'The same customer appears several times, created by an import that ran without matching rules or by manual entry that bypassed the duplicate check.',
 'same customer listed twice, duplicate entries everywhere, multiple records for one client, contacts are duplicated',
 E'1. Run the duplicate detection report scoped to the affected account range.\n2. Identify the surviving master record, normally the one with the most related activity.\n3. Merge the duplicates into the master so related records are re-parented, not orphaned.\n4. Enable the duplicate rule on create and on import to prevent recurrence.\n5. Confirm with the record owner that history is intact after the merge.',
 'Medium', 70, ARRAY['duplicate','records','crm','customer','merge','duplicates','contacts']),

('DAT-004', 'Data', 'Nightly sync between two systems failing',
 'The scheduled integration ends in error and downstream records go stale, typically an expired service credential or a schema change on the source side.',
 'systems are out of sync, changes not appearing in the other system, sync keeps failing, integration error every night',
 E'1. Read the integration run log and capture the first error rather than the cascade after it.\n2. Check whether the service account credential or token has expired.\n3. Compare the source schema against the mapping for a newly added or renamed field.\n4. Correct the mapping or rotate the credential, then trigger a manual run.\n5. Reconcile record counts on both sides and re-enable the schedule.',
 'Critical', 80, ARRAY['sync','integration','failing','systems','nightly','error','schedule','mapping']),

('DAT-005', 'Data', 'Records deleted by accident need restoring',
 'A user removed records they still needed. Recovery depends on whether the deletion was soft, and on the retention window for the object.',
 'deleted something by mistake, need my records back, removed the wrong rows, can you restore what I deleted',
 E'1. Establish exactly what was deleted, by whom and when, from the audit log.\n2. Check the recycle bin for the object; soft deletes are recoverable within the retention window.\n3. Restore from the recycle bin where possible, as it preserves record identifiers.\n4. If the retention window has passed, request a point-in-time restore into a sandbox and re-import the affected rows.\n5. Confirm counts and relationships with the record owner after restore.',
 'High', 90, ARRAY['deleted','restore','recover','records','accident','recycle','removed','backup'])

ON CONFLICT (issue_code) DO NOTHING;


-- ---------------------------------------------------------------------------
-- Inbound queue: 22 requests in natural customer language.
--
-- REQ-1018 through REQ-1021 are the deliberate edge cases — see the comments
-- against each. The suite asserts specific search behaviour for all four.
-- ---------------------------------------------------------------------------
INSERT INTO requests
    (request_ref, customer_name, customer_email, channel, subject, body, priority, status, received_at)
VALUES

('REQ-1001', 'Meera Krishnan', 'meera.krishnan@northwindretail.com', 'Email',
 'Working from home is impossible today',
 'Every time I connect to work from home the connection lasts maybe five minutes and then just cuts out. I reconnect, it happens again. I have been doing this all morning and I have lost two documents because of it. My home broadband is fine, Netflix works perfectly.',
 'High', 'New', now() - interval '35 minutes'),

('REQ-1002', 'Daniel Okafor', 'd.okafor@brightpathlogistics.co.uk', 'Portal',
 'Charged twice in March',
 'I was going through my card statement and there are two payments to you on the 3rd of March, both for 249.00. I only have one account with you and one invoice. Can somebody look into this and put the second one back please.',
 'High', 'New', now() - interval '1 hour 10 minutes'),

('REQ-1003', 'Sarah Whitfield', 'sarah.w@hallamconsulting.com', 'Phone',
 'Cannot get into my account this morning',
 'I tried to sign in a few times and now it is telling me I am locked out. I am fairly sure I was typing the right password. This is the second Monday in a row this has happened to me.',
 'Urgent', 'New', now() - interval '20 minutes'),

('REQ-1004', 'Tom Aldridge', 'tom.aldridge@vantagemedia.io', 'Chat',
 'Nothing is printing',
 'I have sent the same document four times now and nothing is coming out. The little icon says the printer is not available but I am standing right next to it and it is switched on and has paper.',
 'Medium', 'New', now() - interval '2 hours 15 minutes'),

('REQ-1005', 'Priya Ranganathan', 'priya.r@quantumhealthgroup.com', 'Email',
 'Numbers on the weekly report look wrong',
 'I opened the operations dashboard this morning to prepare for the leadership call and the figures are identical to what I saw yesterday afternoon. Volumes definitely moved overnight, so something is not updating.',
 'High', 'New', now() - interval '3 hours'),

('REQ-1006', 'James Fenwick', 'j.fenwick@corbetengineering.com', 'Portal',
 'Second screen went black after the weekend',
 'I plugged everything back in this morning exactly as it was on Friday and now only my laptop screen works. Both of the bigger monitors stay black. I have not changed anything.',
 'Medium', 'New', now() - interval '4 hours 30 minutes'),

('REQ-1007', 'Aisha Rahman', 'aisha.rahman@lumenfinancial.com', 'Email',
 'New phone, now I am stuck outside',
 'I upgraded my handset over the weekend and did not realise the code generator would not come across. Now it asks me to approve on a device I no longer have. I have a client presentation at two so this is quite urgent.',
 'Urgent', 'New', now() - interval '50 minutes'),

('REQ-1008', 'Michael Osei', 'm.osei@stratfordfoods.co.uk', 'Chat',
 'Everything is dragging today',
 'Pages take about thirty seconds to load and file uploads are timing out. A couple of other people on my floor are saying the same. It was completely fine yesterday.',
 'Medium', 'New', now() - interval '1 hour 40 minutes'),

('REQ-1009', 'Elena Marchetti', 'elena.marchetti@borealisdesign.com', 'Email',
 'Bill is much bigger than usual',
 'Our normal monthly amount is around 400 and this month it is just over 900. Nobody here has changed the plan as far as I know. Can someone explain what the extra is for before we pay it.',
 'High', 'New', now() - interval '5 hours'),

('REQ-1010', 'Robert Chen', 'r.chen@pinnacleadvisory.com', 'Portal',
 'Program shuts itself immediately',
 'I double click the icon, the window flashes up for about a second and then vanishes. No error message, nothing. I have restarted the machine twice already.',
 'High', 'New', now() - interval '6 hours 20 minutes'),

('REQ-1011', 'Fiona Gallagher', 'fiona.g@arbormanagement.ie', 'Email',
 'Downloaded file is short',
 'I pulled the quarterly extract this morning and the screen said 4,812 entries but the file I opened only has 1,000 lines in it. I need the complete set for the audit pack.',
 'Medium', 'New', now() - interval '7 hours'),

('REQ-1012', 'Hassan Malik', 'h.malik@crescentproperties.com', 'Phone',
 'People keep saying they cannot hear me',
 'On every call today the other side says I am cutting in and out and sounding robotic. My headset is fine, I tested it on a personal call last night and it was perfect.',
 'High', 'New', now() - interval '55 minutes'),

('REQ-1013', 'Laura Bennett', 'laura.bennett@thornhillgroup.com', 'Portal',
 'No bill arrived this month',
 'We normally get the statement in the first few days of the month and finance has not seen anything. They need it to process payment on time. Could you send a copy across.',
 'Medium', 'New', now() - interval '9 hours'),

('REQ-1014', 'Vikram Sethi', 'vikram.sethi@indusanalytics.com', 'Email',
 'Team drive is refusing me',
 'I could open the shared project area last week and today it throws an error at me the moment I click through. Colleagues on the same team can still get in, so it seems to be just me.',
 'Medium', 'New', now() - interval '11 hours'),

('REQ-1015', 'Nicole Adeyemi', 'n.adeyemi@harbourpointmedia.com', 'Chat',
 'Machine is completely unresponsive',
 'It will not start at all. No lights, no fan, no noise when I press the button. It was working when I shut it down last night. I have tried a different socket already.',
 'Urgent', 'New', now() - interval '15 minutes'),

('REQ-1016', 'Gregory Sanderson', 'g.sanderson@ashfieldpartners.com', 'Email',
 'Mail app is frozen in time',
 'The application still shows my inbox as it was yesterday afternoon. When I log in through the browser the new messages are all sitting there, so they are arriving, just not into the program on my desktop.',
 'High', 'New', now() - interval '2 hours 50 minutes'),

('REQ-1017', 'Anita Desai', 'anita.desai@meridianretail.com', 'Portal',
 'Still no sign of the money',
 'I was told on the 12th that the amount would be returned to my card. It is now nearly three weeks and there is nothing on my statement. I have checked twice with my bank and they say they have received nothing.',
 'High', 'New', now() - interval '13 hours'),

-- EDGE CASE 1 — nothing in the knowledge base covers this. The agent should
-- score everything below MATCH_THRESHOLD and route to `escalate`.
('REQ-1018', 'Charlotte Nkemelu', 'c.nkemelu@westgatelabs.com', 'Email',
 'Question about the contract renewal terms',
 'Our three year agreement is up for renewal in September and I wanted to understand what the notice period is if we decide to change the number of seats, and whether the discount we negotiated at signing carries across. Who is the right person to speak to about this.',
 'Low', 'New', now() - interval '16 hours'),

-- EDGE CASE 2 — genuinely ambiguous between ACC-001 (locked account) and
-- ACC-003 (reset email never arrives). Both should score closely.
('REQ-1019', 'Peter Lindqvist', 'p.lindqvist@nordkappmarine.no', 'Portal',
 'Login problem',
 'I cannot sign in. I tried my password several times without luck and then used the forgotten password option, but no message has turned up in my inbox either. So now I am not sure whether the problem is the password or the account itself.',
 'High', 'New', now() - interval '45 minutes'),

-- EDGE CASE 3 — pure noise. Must not produce a confident resolution.
('REQ-1020', 'Prize Department', 'winner-notification@lucky-draw-intl.biz', 'Email',
 'CONGRATULATIONS!!! Your email has been selected',
 'Dear Lucky Winner, your email address was selected in our international promotional draw held last week. You have won the sum of 850,000 USD. To claim your prize reply immediately with your full name, address, telephone and bank details. Reference code AZ-99120. This offer expires in 48 hours!!!',
 'Low', 'New', now() - interval '18 hours'),

-- EDGE CASE 4 — heavily misspelled. Full-text tokenisation misses these terms,
-- so the pg_trgm similarity signal has to carry the match to HDW-002.
('REQ-1021', 'Brian Kowalczyk', 'b.kowalczyk@fairmountsupplies.com', 'Chat',
 'printr not wroking',
 'the printr is showing as offlien again and my documnets are just sitting in the que not printing. same as last tiem. can someone sort it out pls',
 'Medium', 'New', now() - interval '25 minutes'),

('REQ-1022', 'Sophie Tremblay', 'sophie.tremblay@lacroixmedical.ca', 'Email',
 'Cannot open the budget workbook',
 'The finance spreadsheet we all use will not open any more. It gives me a message saying the file cannot be read and might be damaged. It opened fine on Thursday and I have not moved it anywhere.',
 'High', 'New', now() - interval '21 hours')

ON CONFLICT (request_ref) DO NOTHING;
