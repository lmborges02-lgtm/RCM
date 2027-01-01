# Interface de console por pipes para o RO Monitor.
package Interface::Console::ROMonitor;
use strict;
use warnings;
use base 'Interface';
use Win32::API;
use Time::HiRes qw(time sleep);
use I18N qw(UTF8ToString);
use IO::Handle;
use Encode ();
use JSON::PP ();

sub new {
    my ($class) = @_;
    # OpenKore pode aplicar :utf8 ao STDIN depois da inicialização.
    # sysread precisa de um handle independente em modo binário.
    open my $input, '<&', \*STDIN or die "Cannot duplicate STDIN: $!";
    binmode $input, ':raw' or die "Cannot set binary input: $!";
    open my $output, '>&', \*STDOUT or die "Cannot duplicate STDOUT: $!";
    binmode $output, ':raw' or die "Cannot set binary output: $!";
    $output->autoflush(1);
    my $get = Win32::API->new('kernel32', 'GetStdHandle', 'N', 'N')
        or die "GetStdHandle unavailable: $^E";
    my $peek = Win32::API->new('kernel32', 'PeekNamedPipe', 'NNNNPN', 'I')
        or die "PeekNamedPipe unavailable: $^E";
    my $self = bless { handle => $get->Call(4294967286), input => $input, output => $output, peek => $peek, buffer => '',
                   telemetry => $ENV{RO_MONITOR_STATUS}, sequence => 0, activity => 0, errors => 0 }, $class;
    $self->install_plugin_profiler if $ENV{RO_MONITOR_PROFILE_PLUGINS};
    return $self;
}

sub install_plugin_profiler {
    my ($self) = @_;
    # Diagnóstico opcional para a próxima inicialização. Não altera a seleção de plugins.
    my $ok = eval {
        require Plugins;
        my $original = \&Plugins::load;
        my $current = Win32::API->new('kernel32', 'GetCurrentProcess', '', 'N') or die;
        my $memory = Win32::API->new('psapi', 'GetProcessMemoryInfo', 'NPN', 'I') or die;
        my $handle = $current->Call();
        my $sample = sub {
            my $buffer = pack('L11', 44, (0) x 10);
            return undef unless $memory->Call($handle, $buffer, 44);
            return (unpack('L11', $buffer))[10];
        };
        die "Memory sampling unavailable" unless defined $sample->();
        my $records = {};
        {
            no warnings 'redefine';
            *Plugins::load = sub {
                my $before = $sample->();
                my $result = $original->(@_);
                my $after = $sample->();
                if (defined($before) && defined($after)) {
                    my $name = defined($_[0]) ? $_[0] : 'desconhecido';
                    $name =~ s/.*[\\\/]//;
                    $name = substr($name, 0, 80);
                    $records->{$name} = ($records->{$name} || 0) + $after - $before;
                }
                return $result;
            };
        }
        $self->{plugin_memory} = $records;
        1;
    };
    $self->{plugin_profile_unavailable} = 1 unless $ok;
}

sub emit_status {
    my ($self) = @_;
    return unless $self->{telemetry};
    my $now = time;
    return if $now < ($self->{next_status} || 0);
    $self->{next_status} = $now + 2;
    my $phase = defined($main::state) && $main::state == 6 ? 'ready' : 'starting';
    my $state = 'unknown';
    if ($phase eq 'ready') {
        my $value = eval { $Globals::net && $Globals::net->getState() };
        if (defined $value && $value ne '') {
            my $in_game = eval { Network::IN_GAME() };
            $state = defined($in_game) && $value == $in_game ? 'online' : 'offline' if defined $in_game;
        }
    }
    my $sequence = ++$self->{sequence};
    my $activity = $self->{activity};
    my $errors = $self->{errors};
    my $tele = $self->{teleport_timeouts} || 0;
    my $move = $self->{move_timeouts} || 0;
    my $sources = join(',', @{$self->{error_sources} || []});
    my $output = $self->{output};
    unless ($ENV{RO_MONITOR_DIAGNOSTICS}) {
        print {$output} "\x1eRCM_STATUS " .
            qq({"version":1,"phase":"$phase","state":"$state","sequence":$sequence,"activity":$activity,"errors":$errors,"teleport_timeouts":$tele,"move_timeouts":$move,"error_sources":"$sources"}) . "\x1f";
        return;
    }
    my @loaded;
    {
        no warnings 'once';
        @loaded = map { $_->{name} } grep { ref($_) eq 'HASH' && defined($_->{name}) } @Plugins::plugins;
    }
    my $memory = $self->{plugin_memory};
    my %largest;
    if ($memory) {
        my @names = sort { $memory->{$b} <=> $memory->{$a} } keys %$memory;
        splice(@names, 30) if @names > 30;
        @largest{@names} = @{$memory}{@names};
    }
    my $extra = JSON::PP::encode_json({
        plugins => [map { substr($_, 0, 60) } @loaded[0 .. ($#loaded < 31 ? $#loaded : 31)]],
        plugin_memory => $memory ? \%largest : undef,
        plugin_profile_unavailable => $self->{plugin_profile_unavailable} ? 1 : 0,
    });
    $extra =~ s/^\{//;
    print {$output} "\x1eRCM_STATUS " .
        qq({"version":1,"phase":"$phase","state":"$state","sequence":$sequence,"activity":$activity,"errors":$errors,"teleport_timeouts":$tele,"move_timeouts":$move,"error_sources":"$sources",) . $extra . "\x1f";
}

sub getInput {
    my ($self, $timeout) = @_;
    $self->emit_status;
    $timeout = 0 unless defined $timeout;
    my $deadline = time + ($timeout > 0 ? $timeout : 0);
    while (1) {
        if ($self->{buffer} =~ s/^(.*?)\r?\n//s) {
            my $line = $1;
            return length($line) ? UTF8ToString($line) : undef;
        }
        return undef if $timeout == 0 && time < ($self->{next_check} || 0);
        $self->{next_check} = time + 0.04;
        my $available = pack('L', 0);
        $self->{peek}->Call($self->{handle}, 0, 0, 0, $available, 0)
            or die "RO Monitor input pipe closed";
        my $count = unpack('L', $available);
        if ($count) {
            my $bytes = '';
            my $read = sysread($self->{input}, $bytes, $count > 4096 ? 4096 : $count);
            die "RO Monitor input pipe closed" unless $read;
            $self->{buffer} .= $bytes;
            next;
        }
        return undef if $timeout == 0 || ($timeout > 0 && time >= $deadline);
        sleep(0.02);
        $self->emit_status;
    }
}

sub writeOutput {
    my ($self, $type, $message, $domain) = @_;
    if ($self->{telemetry} && defined($type) && $type eq 'error') {
        # Keep sprite 11 visible without triggering automatic recovery.
        my $busy = defined($domain) && $domain eq 'console' && defined($message)
            && $message =~ /\A(?:\[\d{4}\.\d\d\.\d\d \d\d:\d\d:\d\d\.\d+\] )?NPC or Teleport in queue, finish and try again\s*\z/;
        my $sprite = defined($domain) && $domain eq 'parseMsg_statuslook'
            && defined($message) && $message =~ /\A[^\r\n]* changed unknown sprite type \(11\), write about it to OpenKore developer\s*\z/;
        # Repeated task failures may belong to one delay. Preserve raw counts
        # but count at most one per 10s toward the five-error restart rule.
        my $duplicate = 0;
        if (defined($domain) && $domain eq 'console' && defined($message)
                && $message =~ /\A[^\r\n]+ tried too long to (teleport|move)\s*\z/) {
            ++$self->{$1 . '_timeouts'};
            my $now = time;
            $duplicate = defined($self->{last_task_error}) && $now >= $self->{last_task_error}
                && $now - $self->{last_task_error} < 10;
            $self->{last_task_error} = $now unless $duplicate;
        }
        unless ($busy || $sprite || $duplicate) {
            ++$self->{errors};
            # Log::error caller, without message text or absolute paths.
            my (undef, $file, $line) = caller(2);
            my ($base) = ($file || '') =~ m{([^/\\]+)$};
            $base = 'unknown' unless defined($base) && $base =~ /\A[A-Za-z0-9_.-]{1,64}\z/;
            my $sources = $self->{error_sources} ||= [];
            push @$sources, $base . ':' . ($line || 0);
            shift @$sources if @$sources > 5;
        }
    }
    if ($self->{telemetry} && defined($message) && $message =~ /\S/ && (!defined($type) || $type ne 'error')) {
        # Mensagens repetidas sem mudança não renovam o sinal de atividade.
        if (!defined($self->{last_message}) || $message ne $self->{last_message}) {
            ++$self->{activity};
            $self->{last_message} = $message;
        }
    }
    $message = Encode::encode('UTF-8', $message) if Encode::is_utf8($message);
    my $output = $self->{output};
    print {$output} $message;
}

sub title { return; }
1;
