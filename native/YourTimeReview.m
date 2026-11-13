// Native, offline user review. URL handling navigates only; writes require UI actions.
#import <Cocoa/Cocoa.h>

@interface ReviewController : NSObject <NSApplicationDelegate, NSTableViewDataSource, NSTableViewDelegate>
@property(nonatomic, strong) NSWindow *window;
@property(nonatomic, strong) NSTextField *dayField, *summary, *status, *outcomeField;
@property(nonatomic, strong) NSPopUpButton *project, *activity, *outcomeProject;
@property(nonatomic, strong) NSTableView *table, *outcomes;
@property(nonatomic, strong) NSDictionary *data;
@property(nonatomic, strong) NSMutableArray<NSControl *> *controls;
@property(nonatomic, copy) NSString *source, *python, *fixtureHome, *pendingDay;
@property BOOL busy;
@end

@implementation ReviewController
- (NSTextField *)label:(NSString *)text frame:(NSRect)frame size:(CGFloat)size {
    NSTextField *field = [NSTextField labelWithString:text];
    field.frame = frame;
    field.font = [NSFont systemFontOfSize:size];
    [self.window.contentView addSubview:field];
    return field;
}
- (NSButton *)button:(NSString *)text action:(SEL)action frame:(NSRect)frame {
    NSButton *button = [NSButton buttonWithTitle:text target:self action:action];
    button.frame = frame;
    button.bezelStyle = NSBezelStyleRounded;
    [self.window.contentView addSubview:button];
    [self.controls addObject:button];
    return button;
}
- (NSTextField *)input:(NSString *)placeholder frame:(NSRect)frame {
    NSTextField *field = [[NSTextField alloc] initWithFrame:frame];
    field.placeholderString = placeholder;
    [field setAccessibilityLabel:placeholder];
    [self.window.contentView addSubview:field];
    [self.controls addObject:field];
    return field;
}
- (NSPopUpButton *)popup:(NSString *)label frame:(NSRect)frame {
    NSPopUpButton *popup = [[NSPopUpButton alloc] initWithFrame:frame pullsDown:NO];
    [popup setAccessibilityLabel:label];
    [self.window.contentView addSubview:popup];
    [self.controls addObject:popup];
    return popup;
}
- (NSTableView *)tableWithColumns:(NSArray *)columns frame:(NSRect)frame {
    NSScrollView *scroll = [[NSScrollView alloc] initWithFrame:frame];
    scroll.hasVerticalScroller = YES;
    scroll.borderType = NSBezelBorder;
    NSTableView *table = [[NSTableView alloc] initWithFrame:scroll.bounds];
    table.delegate = self;
    table.dataSource = self;
    table.rowHeight = 27;
    table.usesAlternatingRowBackgroundColors = YES;
    table.columnAutoresizingStyle = NSTableViewLastColumnOnlyAutoresizingStyle;
    table.allowsMultipleSelection = NO;
    for (NSArray *spec in columns) {
        NSTableColumn *column = [[NSTableColumn alloc] initWithIdentifier:spec[0]];
        column.title = spec[1];
        column.width = [spec[2] doubleValue];
        [table addTableColumn:column];
    }
    scroll.documentView = table;
    [self.window.contentView addSubview:scroll];
    return table;
}
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    (void)notification;
    NSDictionary *info = NSBundle.mainBundle.infoDictionary;
    self.source = info[@"YourTimeSource"];
    self.python = info[@"YourTimePython"];
    // Only a separate, unregistered test bundle contains a synthetic home.
    // The installed app cannot select one through a URL or request payload.
    self.fixtureHome = info[@"YourTimeFixtureHome"];
    self.controls = [NSMutableArray array];
    self.window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0,0,1000,760)
             styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
               backing:NSBackingStoreBuffered defer:NO];
    self.window.title = self.fixtureHome ? @"YourTime Review — demonstration data" : @"YourTime Review";
    [self.window center];
    [self label:@"Review your day" frame:NSMakeRect(28,704,600,30) size:25];
    [self label:@"Correct project and activity context. Record what you finished."
          frame:NSMakeRect(29,676,900,22) size:13];
    self.dayField = [self input:@"Date (YYYY-MM-DD)" frame:NSMakeRect(28,630,130,26)];
    NSDateFormatter *formatter = [NSDateFormatter new];
    formatter.dateFormat = @"yyyy-MM-dd";
    formatter.timeZone = [NSTimeZone timeZoneWithName:info[@"YourTimeTimeZone"] ?: @"America/Chicago"];
    self.dayField.stringValue = [formatter stringFromDate:NSDate.date];
    if (self.pendingDay) { self.dayField.stringValue = self.pendingDay; self.pendingDay = nil; }
    [self button:@"Previous" action:@selector(previous:) frame:NSMakeRect(170,629,90,28)];
    [self button:@"Next" action:@selector(next:) frame:NSMakeRect(260,629,70,28)];
    [self button:@"Load day" action:@selector(load:) frame:NSMakeRect(338,629,95,28)];
    [self button:@"Add project…" action:@selector(addProject:) frame:NSMakeRect(836,629,136,28)];
    self.summary = [self label:@"Loading recorded time…" frame:NSMakeRect(29,594,940,22) size:13];
    self.table = [self tableWithColumns:@[@[@"time",@"Time",@170],@[@"duration",@"Recorded",@75],
                     @[@"projects",@"Project",@205],@[@"activities",@"Activity",@220],@[@"apps",@"App",@260]]
                     frame:NSMakeRect(28,326,944,256)];
    [self.table setAccessibilityLabel:@"Observed intervals"];
    [self label:@"Project" frame:NSMakeRect(29,295,95,18) size:12];
    [self label:@"Activity" frame:NSMakeRect(360,295,95,18) size:12];
    self.project = [self popup:@"Correction project" frame:NSMakeRect(25,261,320,29)];
    self.activity = [self popup:@"Correction activity" frame:NSMakeRect(356,261,325,29)];
    [self button:@"Save correction" action:@selector(save:) frame:NSMakeRect(692,261,145,30)];
    [self button:@"Undo interval" action:@selector(clear:) frame:NSMakeRect(840,261,133,30)];
    [self label:@"Completed outcomes" frame:NSMakeRect(28,218,500,25) size:18];
    self.outcomeField = [self input:@"What did you finish?" frame:NSMakeRect(28,179,470,28)];
    self.outcomeProject = [self popup:@"Outcome project" frame:NSMakeRect(505,179,300,29)];
    [self button:@"Record result" action:@selector(record:) frame:NSMakeRect(818,179,155,30)];
    self.outcomes = [self tableWithColumns:@[@[@"label",@"Finished result",@620],@[@"project",@"Project",@300]]
                                    frame:NSMakeRect(28,70,944,99)];
    [self.outcomes setAccessibilityLabel:@"Confirmed outcomes"];
    [self button:@"Retract selected result" action:@selector(retract:) frame:NSMakeRect(765,27,208,30)];
    self.status = [self label:@"Everything stays on this Mac."
                         frame:NSMakeRect(29,20,720,39) size:12];
    self.status.maximumNumberOfLines = 2;
    NSMenu *menu = [NSMenu new];
    NSMenuItem *appMenuItem = [NSMenuItem new];
    NSMenu *appMenu = [NSMenu new];
    [appMenu addItemWithTitle:@"Quit YourTime Review" action:@selector(terminate:) keyEquivalent:@"q"];
    appMenuItem.submenu = appMenu;
    [menu addItem:appMenuItem];
    NSMenuItem *editItem = [NSMenuItem new];
    NSMenu *edit = [[NSMenu alloc] initWithTitle:@"Edit"];
    [edit addItemWithTitle:@"Cut" action:@selector(cut:) keyEquivalent:@"x"];
    [edit addItemWithTitle:@"Copy" action:@selector(copy:) keyEquivalent:@"c"];
    [edit addItemWithTitle:@"Paste" action:@selector(paste:) keyEquivalent:@"v"];
    [edit addItemWithTitle:@"Select All" action:@selector(selectAll:) keyEquivalent:@"a"];
    editItem.submenu = edit;
    [menu addItem:editItem];
    NSApp.mainMenu = menu;
    if (![[NSProcessInfo processInfo].arguments containsObject:@"--background"]) {
        [self.window makeKeyAndOrderFront:nil];
    }
    [self load:nil];
}
- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender { (void)sender; return YES; }
- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender hasVisibleWindows:(BOOL)visible {
    (void)sender;
    if (!visible) [self.window makeKeyAndOrderFront:nil];
    return YES;
}
- (void)application:(NSApplication *)application openURLs:(NSArray<NSURL *> *)urls {
    (void)application;
    for (NSURL *url in urls) {
        if (![url.scheme isEqual:@"yourtime-review"] || ![url.host isEqual:@"review"]) continue;
        NSURLComponents *parts = [NSURLComponents componentsWithURL:url resolvingAgainstBaseURL:NO];
        if (parts.queryItems.count != 1) continue;
        NSURLQueryItem *item = parts.queryItems.firstObject;
        NSPredicate *valid = [NSPredicate predicateWithFormat:@"SELF MATCHES %@", @"[0-9]{4}-[0-9]{2}-[0-9]{2}"];
        if ([item.name isEqual:@"day"] && [valid evaluateWithObject:item.value]) {
            if (self.busy || !self.dayField) self.pendingDay = item.value;
            else { self.dayField.stringValue = item.value; [self load:nil]; }
        }
    }
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}
- (void)request:(NSDictionary *)fields success:(NSString *)success {
    if (self.busy) return;
    self.busy = YES;
    for (NSControl *control in self.controls) control.enabled = NO;
    self.status.stringValue = @"Loading local records…";
    NSMutableDictionary *request = [fields mutableCopy];
    request[@"day"] = self.dayField.stringValue;
    NSData *input = [NSJSONSerialization dataWithJSONObject:request options:0 error:NULL];
    NSString *source = self.source, *python = self.python;
    NSString *home = self.fixtureHome ?: NSHomeDirectory();
    NSInteger selection = self.table.selectedRow;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
        NSDictionary *response;
        @try {
            NSTask *task = [NSTask new];
            task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/sandbox-exec"];
            task.arguments = @[@"-f",[source stringByAppendingPathComponent:@"network-off.sb"],python,
                               [source stringByAppendingPathComponent:@"review_api.py"]];
            task.environment = @{@"HOME":home,@"CFFIXED_USER_HOME":home,@"PATH":@"/usr/bin:/bin:/usr/sbin:/sbin",
                                 @"LANG":@"en_US.UTF-8",@"PYTHONDONTWRITEBYTECODE":@"1"};
            NSPipe *inPipe = [NSPipe pipe], *outPipe = [NSPipe pipe];
            task.standardInput = inPipe;
            task.standardOutput = outPipe;
            task.standardError = [NSFileHandle fileHandleWithNullDevice];
            NSError *error;
            if (![task launchAndReturnError:&error]) @throw [NSException exceptionWithName:@"Launch" reason:@"unavailable" userInfo:nil];
            [inPipe.fileHandleForWriting writeData:input];
            [inPipe.fileHandleForWriting closeFile];
            NSData *output = [outPipe.fileHandleForReading readDataToEndOfFile];
            [task waitUntilExit];
            if (output.length <= 2000000) response = [NSJSONSerialization JSONObjectWithData:output options:0 error:NULL];
        } @catch (NSException *exception) { (void)exception; }
        dispatch_async(dispatch_get_main_queue(), ^{
            self.busy = NO;
            for (NSControl *control in self.controls) control.enabled = YES;
            if ([response[@"ok"] boolValue] && [response[@"data"] isKindOfClass:NSDictionary.class]) {
                self.data = response[@"data"];
                [self populate];
                if (selection >= 0 && selection < (NSInteger)[self.data[@"cells"] count])
                    [self.table selectRowIndexes:[NSIndexSet indexSetWithIndex:selection] byExtendingSelection:NO];
                self.status.stringValue = success;
                if ([fields[@"action"] isEqual:@"outcome"]) self.outcomeField.stringValue = @"";
            } else {
                self.status.stringValue = [response[@"error"] isKindOfClass:NSString.class] ? response[@"error"] :
                    @"Local review is unavailable. Load the day again.";
            }
            if (self.pendingDay) {
                self.dayField.stringValue = self.pendingDay;
                self.pendingDay = nil;
                [self load:nil];
            }
        });
    });
}
- (void)populate {
    [self.table reloadData];
    [self.outcomes reloadData];
    double minutes = [self.data[@"observed_seconds"] doubleValue]/60;
    self.summary.stringValue = [NSString stringWithFormat:@"%.1f min recorded in %lu intervals · Closed 15-minute intervals only · %@",
        minutes,(unsigned long)[self.data[@"cells"] count],self.data[@"timezone"] ?: @""];
    [self.project removeAllItems];
    [self.project addItemsWithTitles:@[@"Keep current project",@"Unassigned"]];
    [self.outcomeProject removeAllItems];
    [self.outcomeProject addItemWithTitle:@"No project"];
    for (NSDictionary *row in self.data[@"projects"]) {
        [self.project addItemWithTitle:row[@"name"]];
        self.project.lastItem.representedObject = row[@"id"];
        [self.outcomeProject addItemWithTitle:row[@"name"]];
        self.outcomeProject.lastItem.representedObject = row[@"id"];
    }
    [self.activity removeAllItems];
    [self.activity addItemWithTitle:@"Keep current activity"];
    for (NSDictionary *row in self.data[@"activities"]) {
        [self.activity addItemWithTitle:row[@"name"]];
        self.activity.lastItem.representedObject = row[@"id"];
    }
}
- (NSInteger)numberOfRowsInTableView:(NSTableView *)table {
    return [self.data[table == self.table ? @"cells" : @"confirmed_outcomes"] count];
}
- (NSView *)tableView:(NSTableView *)table viewForTableColumn:(NSTableColumn *)column row:(NSInteger)index {
    NSDictionary *row = self.data[table == self.table ? @"cells" : @"confirmed_outcomes"][index];
    id value = row[column.identifier];
    if ([column.identifier isEqual:@"duration"]) value = [NSString stringWithFormat:@"%.1f min",[row[@"observed_seconds"] doubleValue]/60];
    if ([value isKindOfClass:NSArray.class]) value = [value componentsJoinedByString:@", "];
    NSTextField *field = [NSTextField labelWithString:[value isKindOfClass:NSString.class] ? value : @"—"];
    field.font = [NSFont systemFontOfSize:12];
    field.lineBreakMode = NSLineBreakByTruncatingTail;
    field.toolTip = field.stringValue;
    return field;
}
- (NSDictionary *)selectedCell {
    NSInteger index = self.table.selectedRow;
    if (index < 0 || index >= (NSInteger)[self.data[@"cells"] count]) {
        self.status.stringValue = @"Select a recorded interval first.";
        return nil;
    }
    NSDictionary *row = self.data[@"cells"][index];
    return @{@"cell_id":row[@"id"],@"source_revision":row[@"source_revision"],@"revision":self.data[@"revision"]};
}
- (void)load:(id)sender { (void)sender; [self request:@{@"action":@"load"} success:@"Saved locally. Dashboard updates on its next scheduled refresh."]; }
- (void)shift:(NSInteger)delta {
    NSDateFormatter *formatter = [NSDateFormatter new]; formatter.dateFormat = @"yyyy-MM-dd";
    formatter.timeZone = [NSTimeZone timeZoneWithName:NSBundle.mainBundle.infoDictionary[@"YourTimeTimeZone"] ?: @"America/Chicago"];
    NSDate *day = [formatter dateFromString:self.dayField.stringValue];
    if (!day) { self.status.stringValue = @"Enter a date as YYYY-MM-DD."; return; }
    NSCalendar *calendar = [[NSCalendar alloc] initWithCalendarIdentifier:NSCalendarIdentifierGregorian];
    calendar.timeZone = formatter.timeZone;
    self.dayField.stringValue = [formatter stringFromDate:[calendar dateByAddingUnit:NSCalendarUnitDay value:delta toDate:day options:0]];
    [self load:nil];
}
- (void)previous:(id)sender { (void)sender; [self shift:-1]; }
- (void)next:(id)sender { (void)sender; [self shift:1]; }
- (void)save:(id)sender {
    (void)sender;
    NSDictionary *cell = [self selectedCell]; if (!cell) return;
    NSMutableDictionary *request = [cell mutableCopy]; request[@"action"] = @"correct";
    NSInteger index = self.project.indexOfSelectedItem;
    request[@"project_mode"] = index == 0 ? @"keep" : (index == 1 ? @"none" : @"set");
    if (index > 1) request[@"project_id"] = self.project.selectedItem.representedObject;
    if (self.activity.indexOfSelectedItem > 0) request[@"activity_kind"] = self.activity.selectedItem.representedObject;
    [self request:request success:@"Correction saved for recorded time only. Undo interval restores the observed inference."];
}
- (void)clear:(id)sender {
    (void)sender; NSDictionary *cell = [self selectedCell]; if (!cell) return;
    NSMutableDictionary *request = [cell mutableCopy]; request[@"action"] = @"clear";
    [self request:request success:@"Correction removed. Observed context is restored."];
}
- (void)record:(id)sender {
    (void)sender;
    NSMutableDictionary *request = [@{@"action":@"outcome",@"label":self.outcomeField.stringValue} mutableCopy];
    if (self.outcomeProject.indexOfSelectedItem > 0) request[@"project_id"] = self.outcomeProject.selectedItem.representedObject;
    [self request:request success:@"Completed outcome recorded from your confirmation."];
}
- (void)retract:(id)sender {
    (void)sender; NSInteger row = self.outcomes.selectedRow;
    if (row < 0 || row >= (NSInteger)[self.data[@"confirmed_outcomes"] count]) {
        self.status.stringValue = @"Select a completed result first."; return;
    }
    [self request:@{@"action":@"retract",@"id":self.data[@"confirmed_outcomes"][row][@"id"]}
          success:@"Result retracted. It will no longer count as a confirmed outcome."];
}
- (void)addProject:(id)sender {
    (void)sender;
    NSAlert *alert = [NSAlert new]; alert.messageText = @"Add a project";
    alert.informativeText = @"Use a distinctive alias that appears in the active title or document. Separate aliases with commas.";
    [alert addButtonWithTitle:@"Save project"]; [alert addButtonWithTitle:@"Cancel"];
    NSView *accessory = [[NSView alloc] initWithFrame:NSMakeRect(0,0,360,78)];
    NSTextField *name = [[NSTextField alloc] initWithFrame:NSMakeRect(0,45,360,25)];
    name.placeholderString = @"Project name"; [name setAccessibilityLabel:@"Project name"];
    NSTextField *aliases = [[NSTextField alloc] initWithFrame:NSMakeRect(0,7,360,25)];
    aliases.placeholderString = @"Distinctive title aliases (optional)"; [aliases setAccessibilityLabel:@"Project aliases"];
    [accessory addSubview:name]; [accessory addSubview:aliases]; alert.accessoryView = accessory;
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse response) {
        if (response != NSAlertFirstButtonReturn) return;
        NSMutableArray *items = [NSMutableArray array];
        for (NSString *value in [aliases.stringValue componentsSeparatedByString:@","]) {
            NSString *trimmed = [value stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
            if (trimmed.length) [items addObject:trimmed];
        }
        [self request:@{@"action":@"project",@"name":name.stringValue,@"aliases":items} success:@"Project saved. You can now assign recorded intervals to it."];
    }];
}
@end

int main(int argc, const char *argv[]) {
    (void)argc; (void)argv;
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        ReviewController *controller = [ReviewController new];
        app.delegate = controller;
        [app run];
    }
    return 0;
}
