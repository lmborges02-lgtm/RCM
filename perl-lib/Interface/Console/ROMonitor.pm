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

sub new {
    my ($class) = @_;
    binmode STDIN;
    binmode STDOUT;
    STDOUT->autoflush(1);
    my $get = Win32::API->new('kernel32', 'GetStdHandle', 'N', 'N')
        or die "GetStdHandle unavailable: $^E";
    my $peek = Win32::API->new('kernel32', 'PeekNamedPipe', 'NNNNPN', 'I')
        or die "PeekNamedPipe unavailable: $^E";
    return bless { handle => $get->Call(4294967286), peek => $peek, buffer => '' }, $class;
}

sub getInput {
    my ($self, $timeout) = @_;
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
            my $read = sysread(STDIN, $bytes, $count > 4096 ? 4096 : $count);
            die "RO Monitor input pipe closed" unless $read;
            $self->{buffer} .= $bytes;
            next;
        }
        return undef if $timeout == 0 || ($timeout > 0 && time >= $deadline);
        sleep(0.02);
    }
}

sub writeOutput {
    my ($self, $type, $message, $domain) = @_;
    $message = Encode::encode('UTF-8', $message) if Encode::is_utf8($message);
    print STDOUT $message;
}

sub title { return; }
1;
